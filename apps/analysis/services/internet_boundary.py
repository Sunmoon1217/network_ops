"""互联网资产统计（旧「边界可达链路大表」升级口径）：以分组边界设备的负载均衡 VIP 为基线级联展开。

计算全部在**资产域**（``LoadBalancerService`` / ``DomainAsset`` / ``Device``），不查配置域。
链路：分组配置（``NETOPS_BOUNDARY_GROUP_KEYWORDS``，``[{"生产": ["INT-BR", ...], "测试": [...]}]``）
命中设备名且类型为负载（slb / gslb）→ 其 ``LoadBalancerService`` 资产即边界 VIP（排除全零
``0.0.0.0`` / ``::``）→ VIP 反查 ``DomainAsset.vips`` 得域名（查不到也保留、域名留空）→ 三级级联：
公网 VIP 的成员查 LB 资产，命中记**内网LTM VIP**、未命中记**服务器地址端口**；内网LTM VIP 的
成员再查一次，命中记**内部SLB**、未命中记**服务器地址端口**。固定三级，不再往下。

行粒度 = 公网VIP × 域名 × 内网LTM VIP；一行的服务器列合并成 ``地址#端口`` 列表。
服务器地址端口里再分流一列「外部地址端口」：未命中 LB 资产且地址非私网（IPv4/IPv6 private）的成员落这列（与服务器列互斥）。

env 覆盖走同名的 JSON 串（``NETOPS_BOUNDARY_GROUP_KEYWORDS='{"生产": [...]}'``）。
结果整表缓存在 Redis（一份全量行，group / search 过滤在读取侧内存做）：无缓存时读请求触发
现算；「统计」按钮（``recompute=True``）强制重算；并发重算靠 Redis 锁串行化，等锁方拿新缓存。

列口径与缓存细节见 handbook/analysis.md。
"""

import ipaddress
import json
from logging import getLogger

from django.conf import settings
from django.utils import timezone

from assets.models import Device, DomainAsset, LoadBalancerService
from core import config

logger = getLogger("analysis.services.internet_boundary")

#: VIP 地址的「全零」哨兵：默认路由 / 全零地址不携带具体可达信息，基线里必须排除
BOUNDARY_ZERO_ADDRESSES = frozenset({"0.0.0.0", "::"})

#: Redis 缓存键：整表一行一 JSON 的 list + computed_at 元信息（约 500 行，整体一个 key）
CACHE_KEY = "internet_boundary:rows"
#: 重算锁键（跨进程串行化，拿不到锁的等锁方读新缓存）
LOCK_KEY = "internet_boundary:recompute"
#: 等锁方轮询间隔 / 最长等待（秒）：正常重算秒级完成，30s 足够覆盖慢库
_LOCK_POLL_SECONDS = 0.5
_LOCK_WAIT_SECONDS = 30.0
#: 缓存 TTL：仅作脏数据兜底，正常靠统计按钮重算
CACHE_TTL_SECONDS = 86400
#: 重算锁 TTL（秒）：进程被杀后锁最多残留这么久
LOCK_TIMEOUT_SECONDS = 120


def _redis():
    """独立短连接客户端（decode + 短超时），与 flow_runtime 的共享池分开。"""
    import redis

    return redis.from_url(settings.REDIS_URL, decode_responses=True, socket_timeout=10, socket_connect_timeout=5)


def _group_keywords() -> dict[str, list[str]]:
    """设备分组：运行级配置 ``NETOPS_BOUNDARY_GROUP_KEYWORDS``（list 口径，单元素包一个 dict）。

    返回 ``{环境名: [关键字, ...]}``；非法结构（非 dict、值非字符串数组）跳过并告警，
    全部非法时回落 schema 默认值，避免配置写错导致整页空白。
    """
    raw = config.get_list("NETOPS_BOUNDARY_GROUP_KEYWORDS")
    merged: dict[str, list[str]] = {}
    for item in raw:
        if not isinstance(item, dict):
            logger.warning("边界分组配置元素不是 dict，已跳过：%r", item)
            continue
        for env_name, keywords in item.items():
            if isinstance(keywords, str):
                keywords = [keywords]
            if not isinstance(keywords, list) or not all(isinstance(k, str) and k.strip() for k in keywords):
                logger.warning("边界分组 %s 的关键字数组非法，已跳过：%r", env_name, keywords)
                continue
            merged.setdefault(str(env_name), []).extend(k.strip() for k in keywords)
    if not merged:
        default = config.SETTING_DEFAULTS["NETOPS_BOUNDARY_GROUP_KEYWORDS"]
        merged = {k: list(v) for k, v in default[0].items()}
    return merged


def boundary_env_names() -> list[str]:
    """分组配置里的全部环境名（供接口告诉前端过滤器选项），按配置声明顺序去重。"""
    return list(_group_keywords())


def _boundary_host_env(groups: dict[str, list[str]]) -> dict[str, str]:
    """边界设备表：``{主机名大写: 环境名}``。

    设备名整段子串命中关键字（大小写不敏感）且 ``device_type`` 是负载（slb / gslb）；
    一个设备命中多个环境名时按配置声明顺序取先命中的环境。
    LB 资产 ``environment`` 字段不可靠（现场全是 prod），分组只认设备名命中，不按资产环境过滤。
    """
    result: dict[str, str] = {}
    for hostname in Device.objects.filter(device_type__in=("slb", "gslb")).values_list("hostname", flat=True):
        name_upper = str(hostname or "").upper()
        if not name_upper or name_upper in result:
            continue
        for env_name, keywords in groups.items():
            if any(keyword.upper() in name_upper for keyword in keywords):
                result[name_upper] = env_name
                break
    return result


def _vip_domain_index() -> tuple[dict[str, dict[str, set[str]]], dict[str, dict[str, set[str]]]]:
    """域名反查索引：``(精确 ``地址#端口`` → {域名: {VS端口}}, 裸地址 → {域名: {VS端口}})``。

    来源 ``DomainAsset.vips``（元素形如 ``119.254.194.175#443``）；``地址#0`` / 裸地址是
    GTM VS 无端口（透明发布）的写法，只进裸地址桶。GTM 记录端口常与实际 VIP 端口
    不一致，调用方精确未命中时按裸地址回退（同地址多端口 VIP 会重复携带同一批域名，
    先全量展开人工去重的口径下可接受）。域名 → VS 端口集合供「域名VS端口」列取用：
    记录端口为 0 / 缺失时该端口集为空（透明发布无端口可展示）。
    """
    table: dict[str, dict[str, set[str]]] = {}
    by_addr: dict[str, dict[str, set[str]]] = {}
    for fqdn, vips in DomainAsset.objects.values_list("fqdn", "vips"):
        name = str(fqdn or "").strip().rstrip(".").lower()
        if not name or not isinstance(vips, list):
            continue
        for entry in vips:
            text = str(entry or "").strip()
            if not text:
                continue
            addr, sep, port = text.rpartition("#")
            if not sep:
                addr, port = text, ""
            addr = addr.strip().strip("[]").lower()
            port = port.strip()
            if not addr:
                continue
            if port and port != "0":
                table.setdefault(f"{addr}#{port}", {}).setdefault(name, set()).add(port)
            # 裸地址桶并入全部端口；#0 / 缺失归一成空集（透明发布无端口可展示）
            by_addr.setdefault(addr, {}).setdefault(name, set()).add(port if port != "0" else "")
    return table, by_addr


def _split_members(members: list) -> list[str]:
    """归一成员列表：非空字符串、去空白；保持原顺序。"""
    return [str(member).strip() for member in members if str(member or "").strip()] if isinstance(members, list) else []


def _member_addr(member: str) -> str:
    """取 ``地址#端口`` 成员的地址段（剥 IPv6 方括号）；裸成员原样返回。"""
    return member.rpartition("#")[0].strip().strip("[]") if "#" in member else member.strip()


def _is_external_addr(member: str) -> bool:
    """成员地址是否公网地址：非私网且非全零（IPv4/IPv6 的 private 均按 stdlib ``is_private`` 判）。

    地址解析失败（空串 / 段端口名等异常数据）返回 False，保守留在服务器地址端口列。
    """
    addr = _member_addr(member)
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return not ip.is_private and addr not in BOUNDARY_ZERO_ADDRESSES


def compute_rows() -> tuple[list[dict], str]:
    """现算全量行（不含过滤），返回 ``(rows, computed_at)``。

    行字段：``group``（环境名）/ ``boundary_device``（命中的边界设备名）/ ``fqdns``
    （域名列表，可空）/ ``vip_vs_ports``（该域名在 DomainAsset 里对应 VIP 记录的端口列表，可空）/
    ``vip_target``（公网地址端口）/ ``inner_vip``（内网LTM VIP，空=公网 VIP
    成员未命中 LB 资产）/ ``slb_targets``（内部SLB 列表）/ ``server_targets``（服务器地址端口列表）/
    ``external_targets``（外部地址端口列表，服务器列里地址非私网的成员）。
    """
    groups = _group_keywords()
    host_env = _boundary_host_env(groups)

    lb_by_key: dict[str, tuple[list[str], list[str]]] = {}
    boundary_services: list[tuple[str, str]] = []  # (环境名, asset_key)
    for asset_key, _vip, _port, members, devices in LoadBalancerService.objects.values_list("asset_key", "vip", "port", "members", "devices"):
        key = str(asset_key or "").strip()
        if not key:
            continue
        member_list = _split_members(members)
        device_names = [str(d).strip() for d in devices if str(d or "").strip()] if isinstance(devices, list) else []
        lb_by_key[key] = (member_list, device_names)
        addr = key.rpartition("#")[0].strip().strip("[]") if "#" in key else key.strip()
        if addr in BOUNDARY_ZERO_ADDRESSES:
            continue
        for hostname in device_names:
            env_name = host_env.get(hostname.upper())
            if env_name:
                boundary_services.append((env_name, key))
                break

    vip_domains, domains_by_addr = _vip_domain_index()

    rows: list[dict] = []
    for env_name, vip_key in sorted(set(boundary_services)):
        members, vip_devices = lb_by_key.get(vip_key, ([], []))
        # 域名反查：先精确 ``地址#端口``，未命中按裸地址回退（GTM 记录端口常与 VIP 端口不一致）
        addr, sep, port = vip_key.rpartition("#")
        if not sep:
            addr, port = vip_key, ""
        addr = addr.strip().strip("[]").lower()
        domain_ports = vip_domains.get(f"{addr}#{port.strip()}") if port.strip() != "0" else None
        if domain_ports is None:
            domain_ports = domains_by_addr.get(addr, {})
        fqdn_keys = sorted(domain_ports) or [""]
        # 一级级联：成员命中 LB 资产 → 内网LTM VIP；未命中按地址公私分流到外部/服务器地址端口
        inner_keys: list[str] = []
        direct_servers: list[str] = []
        direct_externals: list[str] = []
        for member in members:
            if member in lb_by_key:
                inner_keys.append(member)
            elif _is_external_addr(member):
                direct_externals.append(member)
            else:
                direct_servers.append(member)
        inner_keys = sorted(set(inner_keys)) or [""]
        for fqdn in fqdn_keys:
            for inner in inner_keys:
                slb_targets: list[str] = []
                server_targets = list(direct_servers)
                external_targets = list(direct_externals)
                if inner:
                    # 二级级联：内网LTM VIP 的成员命中 LB 资产 → 内部SLB；未命中按地址公私分流
                    # 命中资产的非全零 VIP（哪怕挂在非边界设备上）也算内部SLB，只有全零地址降为服务器
                    for member in lb_by_key[inner][0]:
                        member_addr = _member_addr(member)
                        if member in lb_by_key and member_addr not in BOUNDARY_ZERO_ADDRESSES:
                            slb_targets.append(member)
                        elif _is_external_addr(member):
                            external_targets.append(member)
                        else:
                            server_targets.append(member)
                row = {
                    "group": env_name,
                    "boundary_device": ", ".join(sorted({h for h in vip_devices if h.upper() in host_env})),
                    "fqdns": [fqdn] if fqdn else [],
                    # 剔除透明发布的空端口占位（#0 / 裸地址记录）
                    "vip_vs_ports": sorted(port for port in domain_ports.get(fqdn, set()) if port),
                    "vip_target": vip_key,
                    "inner_vip": inner,
                    "slb_targets": sorted(set(slb_targets)),
                    "server_targets": sorted(set(server_targets)),
                    "external_targets": sorted(set(external_targets)),
                }
                rows.append(row)

    rows.sort(key=lambda row: (row["group"], row["vip_target"], row["inner_vip"], row["fqdns"][0] if row["fqdns"] else ""))
    computed_at = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")
    return rows, computed_at


def _load_cache() -> dict | None:
    """读 Redis 整表缓存；不存在 / 反序列化失败返回 None。"""
    try:
        raw = _redis().get(CACHE_KEY)
    except Exception:
        logger.warning("读取边界大表缓存失败", exc_info=True)
        return None
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        logger.warning("边界大表缓存 JSON 非法，视为无缓存", exc_info=True)
        return None
    return payload if isinstance(payload, dict) and isinstance(payload.get("rows"), list) else None


def _save_cache(rows: list[dict], computed_at: str) -> None:
    """整表写 Redis（失败只告警，不阻塞响应）。"""
    try:
        _redis().set(CACHE_KEY, json.dumps({"rows": rows, "computed_at": computed_at}, ensure_ascii=False), ex=CACHE_TTL_SECONDS)
    except Exception:
        logger.warning("写入边界大表缓存失败", exc_info=True)


def get_rows(recompute: bool = False) -> dict:
    """取整表数据：``{"rows": [...], "computed_at": "..."}``。

    - 无缓存或 ``recompute=True``：重算并回写缓存；并发重算靠 Redis 锁串行化——
      拿不到锁的调用轮询等新缓存出现（正常重算秒级），超时后自己算（不写缓存）。
    - 其余情况直接返回缓存。
    """
    if not recompute:
        cached = _load_cache()
        if cached is not None:
            return cached

    client = _redis()
    lock = client.lock(LOCK_KEY, timeout=LOCK_TIMEOUT_SECONDS, blocking_timeout=0)
    acquired = False
    try:
        acquired = lock.acquire()
    except Exception:
        logger.warning("获取边界大表重算锁失败，直接现算", exc_info=True)
    if acquired:
        rows, computed_at = compute_rows()
        _save_cache(rows, computed_at)
        return {"rows": rows, "computed_at": computed_at}

    # 别的进程在重算：轮询等新缓存
    import time as _time

    deadline = _time.monotonic() + _LOCK_WAIT_SECONDS
    while _time.monotonic() < deadline:
        _time.sleep(_LOCK_POLL_SECONDS)
        cached = _load_cache()
        if cached is not None:
            return cached
    rows, computed_at = compute_rows()
    return {"rows": rows, "computed_at": computed_at}


def _normalize_params(params: dict | None) -> dict:
    """查询参数归一：``group``（多选，list 或逗号串）、``search``；空值视为不过滤。"""
    params = params or {}
    raw_group = params.get("group") or []
    if isinstance(raw_group, str):
        groups = [item.strip() for item in raw_group.split(",") if item.strip()]
    else:
        groups = [str(item).strip() for item in raw_group if str(item).strip()]
    return {"groups": set(groups), "search": str(params.get("search") or "").strip().lower()}


def filter_rows(rows: list[dict], params: dict | None) -> list[dict]:
    """过滤：``group`` 命中环境名集合（多选，空=全部）；``search`` 匹配公网地址端口 / 域名 / 域名VS端口 / 内网LTM VIP / 内部SLB / 服务器地址 / 外部地址 / 边界设备。"""
    parsed = _normalize_params(params)
    if parsed["groups"]:
        rows = [row for row in rows if row.get("group") in parsed["groups"]]
    term = parsed["search"]
    if term:
        rows = [
            row
            for row in rows
            if term in row["vip_target"].lower()
            or term in row["inner_vip"].lower()
            or term in row["boundary_device"].lower()
            or any(term in fqdn.lower() for fqdn in row["fqdns"])
            or any(term in port.lower() for port in row["vip_vs_ports"])
            or any(term in target.lower() for target in row["slb_targets"])
            or any(term in target.lower() for target in row["server_targets"])
            or any(term in target.lower() for target in row["external_targets"])
        ]
    return rows


def build_rows(params: dict | None = None, recompute: bool = False) -> dict:
    """接口出口：取（或重算）整表并按参数过滤，附 ``computed_at`` 与分组选项。"""
    payload = get_rows(recompute=recompute)
    rows = filter_rows(payload["rows"], params)
    return {"rows": rows, "computed_at": payload.get("computed_at", ""), "groups": boundary_env_names()}
