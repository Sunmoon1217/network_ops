"""边界驱动大表（INT-BR / INT-LLB 可达链路）：从边界 VIP 出发 → 反查域名 → 展开 LTM 链路。

与 ``internet_soft``（域名驱动、自上而下）相反，本页以 ``Device.hostname`` 命中
``BR`` / ``LLB`` 关键字的边界设备为基准，取其**非全零 VIP**（排除 ``0.0.0.0`` / ``::``）
作为「边界可达 VIP」集（关键字默认 ``INT-BR`` / ``INT-LLB``，排除测试环境与 PBR 误命中）；
再按归一地址反查引用它的域名（GTM 池成员 → GTM 虚拟服务器
``ip_address``，即 DNS 记录值），未命中域名的 VIP 也保留（域名列留空，人工补全）。
「内网地址」列直接取边界 VS 自己池成员的 ``地址#端口``（下一跳），不沿链路级联到最终
内网终点。

一个 VIP 命中多个域名、一个域名解析成多个 VIP 都靠**全量笛卡尔展开**表达（多行），
去重交给人工——因此这里不做算法折叠，也不建快照表（现算 + 内存分页）。

链路解析复用 ``analysis.internet_soft`` 的 ``_AssetIndex`` / ``_expand_ltm_virtual`` /
``_level_fields`` 等：先建 VIP→域名反查索引，再从每个边界 VIP（一个 ``地址#端口``
一行）取其池成员作「内网地址」。列口径见 handbook/analysis.md。
"""

from analysis.internet_soft import (
    MAX_NESTED_DEPTH,
    SOFT_LEVEL_COUNT,
    _AssetIndex,
    _expand_ltm_virtual,
    _join_ip_port,
    _level_fields,
    _normalize_ip,
    _parse_member_entry,
)
from assets.models import DomainAsset
from configs.models import GtmPool, GtmWideip, LtmVirtualServer
from core import config

# 边界 VIP 地址的「全零」哨兵：IPv4 / IPv6 的默认（全零）地址都不携带具体可达信息，必须排除
BOUNDARY_ZERO_ADDRESSES = frozenset({"0.0.0.0", "::"})

# VS 端口的「无端口」哨兵：透明发布条目常把端口写 0，与空串同等对待（Python 里 "0" 是真值，不能直接判）
NO_PORT_SENTINELS = frozenset({"", "0"})


def _has_vs_port(virtual: LtmVirtualServer) -> bool:
    """VS 是否携带有效端口：空串与 ``0``（透明发布条目的无端口写法）都算无端口。"""
    return str(virtual.vs_port or "").strip() not in NO_PORT_SENTINELS


class _BoundaryIndex(_AssetIndex):
    """边界分析索引：在软资产索引基础上加两张反查表。

    - ``vip_to_fqdns``：归一地址 → 引用它的归一 FQDN 集合。来源是
      ``GtmWideip → GtmPool → members → GtmVServer.ip_address``（即 DNS 记录值），
      用于「VIP → 域名」反查，覆盖一个 VIP 命中多个域名的情况。
    - ``boundary_device_ids``：``Device.hostname`` 命中边界关键字（默认 INT-BR / INT-LLB）且设备
      类型为负载（slb / gslb）的设备 id 集合，边界 VIP 只从这些设备上的 LTM 虚拟服务器取。
    """

    def __init__(self) -> None:
        super().__init__()

        # 归一 FQDN → GtmVServer 地址，反推出「VIP → 归一 FQDN 集合」
        self.vip_to_fqdns: dict[str, set[str]] = {}
        for fqdn, wideips in self.wideips_by_fqdn.items():
            device_ids = {wideip.device_id for wideip in wideips}
            pairs = {(wideip.device_id, name) for wideip in wideips for name in wideip.pool_names}
            if not pairs:
                continue
            pools = GtmPool.objects.filter(device_id__in=device_ids, name__in={name for _, name in pairs})
            for pool in pools:
                if (pool.device_id, pool.name) not in pairs:
                    continue  # 同名池可能属于其它设备，只认本设备引用的
                for entry in pool.members or []:
                    server_name, vs_name, _ = _parse_member_entry(entry)
                    vserver = self.find_vserver(server_name, vs_name)
                    if not vserver or not vserver.ip_address:
                        continue
                    normalized = _normalize_ip(vserver.ip_address)
                    # 全零记录值不携带可达信息，既不算边界 VIP 也不该进反查表（防脏数据）
                    if not normalized or normalized in BOUNDARY_ZERO_ADDRESSES:
                        continue
                    self.vip_to_fqdns.setdefault(normalized, set()).add(fqdn)

        self.boundary_device_ids = _boundary_device_ids()


def _boundary_keywords() -> tuple[str, ...]:
    """边界设备关键字：运行级配置 ``NETOPS_BOUNDARY_HOST_KEYWORDS``（逗号 / 顿号分隔），默认 INT-BR / INT-LLB。

    用带连字符的整段而不是裸 BR / LLB：TEST-LLB01（测试环境）与 EDGE-PBR01（PBR 含 BR
    子串）都会被子串匹配误命中，整段才贴边界命名规范。
    """
    raw = config.get_str("NETOPS_BOUNDARY_HOST_KEYWORDS")
    parts = raw.replace("，", ",").replace("、", ",").split(",")
    return tuple(part.strip() for part in parts if part.strip())


def _boundary_device_ids() -> set[int]:
    """``Device.hostname`` 命中任一关键字的**负载类**（slb / gslb）设备 id 集合。

    负载配置（LTM VS / 池）只存在于负载均衡设备上；BR 关键字会同时命中防火墙等设备，
    防火墙行里的 ``LtmVirtualServer`` 是另一台 LLB 配置的解析归属，不作边界基准。
    """
    from assets.models import Device

    ids: set[int] = set()
    for keyword in _boundary_keywords():
        ids |= set(Device.objects.filter(hostname__icontains=keyword, device_type__in=("slb", "gslb")).values_list("id", flat=True))
    return ids


def _is_boundary_vip(virtual: LtmVirtualServer, index: _BoundaryIndex) -> bool:
    """边界 VIP 判定：设备是边界设备、地址非全零即可；未命中域名也保留（域名列留空）。"""
    if virtual.device_id not in index.boundary_device_ids:
        return False
    normalized = _normalize_ip(virtual.vs_address)
    if not normalized or normalized in BOUNDARY_ZERO_ADDRESSES:
        return False
    return True


def _boundary_vip_candidates(index: _BoundaryIndex) -> list[LtmVirtualServer]:
    """边界 VIP 候选：边界设备上的 LTM 虚拟服务器，按 VIP 地址、端口排序（去重前）。"""
    return [
        virtual
        for virtual in LtmVirtualServer.objects.filter(device_id__in=index.boundary_device_ids).select_related("device").order_by("vs_address", "vs_port", "pk")
        if _is_boundary_vip(virtual, index)
    ]


def _link_index(base: _BoundaryIndex) -> _AssetIndex:
    """构造剔除边界设备后的链路索引（复用 base 已建好的其余索引）。

    边界 VIP 常在对侧 LLB 上有同地址的备发布条目，级联级按地址退化匹配会横向跳到
    对侧、终点变成公网地址；链路解析用的 LTM VS 索引只保留非边界设备。
    """
    link = _AssetIndex()
    link.__dict__.update(base.__dict__)
    link.ltm_virtuals = {key: [v for v in vs if v.device_id not in base.boundary_device_ids] for key, vs in base.ltm_virtuals.items()}
    link.ltm_virtuals = {k: v for k, v in link.ltm_virtuals.items() if v}
    link.ltm_virtuals_by_addr = {key: [v for v in vs if v.device_id not in base.boundary_device_ids] for key, vs in base.ltm_virtuals_by_addr.items()}
    link.ltm_virtuals_by_addr = {k: v for k, v in link.ltm_virtuals_by_addr.items() if v}
    return link


def _scope_for_wideips(wideips: list[GtmWideip], index: _BoundaryIndex) -> str:
    """VIP 命中域名的内外网：任一来源设备属外网 GTM 分组即外网，否则内网。"""
    for wideip in wideips:
        if wideip.device_id in index.external_gtm_device_ids:
            return DomainAsset.SCOPE_EXTERNAL
    return DomainAsset.SCOPE_INTERNAL


def _seed_soft_rows(virtual, wideips: list[GtmWideip], link_index: _AssetIndex) -> list[dict]:
    """从边界 VIP 自身出发取其池成员生成行（不经域名域侧的退化匹配）。

    软资产链路的入口是 ``find_ltm_virtual(记录值地址, 端口)`` 退化匹配：同地址可能在
    别的设备（主备 / 另一对 LLB）上也有 VS，按 pk 最小命中后终点变成公网地址。边界
    大表只需要 VIP 的下一跳，直接把命中的边界 VS 交给 ``_expand_ltm_virtual``（成员级
    联仍能命中非边界设备的下层 VS，但终点只取本设备池成员自身），无池 / 无成员的
    VS 没有下一跳，``final_target`` 留空。``wideips`` 仅供行骨架取 device_hostname，
    可为空（无域名 VIP 保留时传 []）。
    """
    ltm = _expand_ltm_virtual(virtual, link_index, MAX_NESTED_DEPTH - 1)

    device_hostname = str(wideips[0].device.hostname) if wideips else str(virtual.device.hostname)
    rows: list[dict] = []
    for member in ltm.get("members") or []:
        address = str(member.get("address") or "")
        row: dict = {"fqdn": "", "device_hostname": device_hostname}
        for level_index in range(SOFT_LEVEL_COUNT):
            row.update(_level_fields(level_index + 1, ltm if level_index == 0 else None, member if level_index == 0 else None))
        row["final_target"] = _join_ip_port(address, str(member.get("port") or ""))
        row["final_type"] = "member"
        row["final_ip"] = address
        rows.append(row)
    return rows


def build_boundary_rows(params: dict | None = None) -> list[dict]:
    """边界驱动大表现算：每个边界 VIP（一个 ``地址#端口`` 一行）× 每个命中域名，全量展开成「一行一条链路」。

    精简口径每行只输出：``vip`` / ``vip_target``（VIP 地址、``地址#端口``）、``fqdn``（命中域名，
    未命中域名时为空）、``final_target``（VIP 对应的内网地址，即边界 VS 池成员的 ``地址#端口``，
    无池 / 无成员时为空）；
    ``boundary_devices`` / ``vip_fqdn_count`` / ``asset_scope`` / ``final_type`` 作为内部字段保留（排序与
    过滤用），页面与导出不展示。同一 VIP 命中多个域名会各出一行，多对多靠多行表达、去重交给人工。
    未命中任何域名的边界 VIP 也保留（域名列留空，靠人工补全）。
    过滤参数 ``search``（VIP / 域名 / 内网地址子串）生效，``scope`` / ``boundary_device`` 保留解析但不
    再过滤。
    """
    params = _normalize_params(params or {})
    index = _BoundaryIndex()
    # 链路索引剔除边界设备自身：边界 VIP 常在另一对 LLB 上有同地址的备 VS，
    # 级联级若允许命中边界设备，链路会横向跳到对侧公网地址
    link_index = _link_index(index)

    candidates = _boundary_vip_candidates(index)
    # VIP 无端口（如 GTM 记录值端口写 0 的发布条目）时，同归一地址的边界 VS 都要参与解析
    siblings_by_addr: dict[str, list[LtmVirtualServer]] = {}
    for candidate in candidates:
        siblings_by_addr.setdefault(_normalize_ip(candidate.vs_address), []).append(candidate)

    rows: list[dict] = []
    for virtual in candidates:
        normalized = _normalize_ip(virtual.vs_address)
        fqdns = index.vip_to_fqdns.get(normalized, set())
        vip_target = f"{virtual.vs_address}#{virtual.vs_port}" if _has_vs_port(virtual) else str(virtual.vs_address)
        vip_devices = str(virtual.device.hostname)
        # 仅无端口 VS（如端口 0 的透明发布条目）才借用同归一地址的边界 VS 作种子；
        # 自带端口的 VS 只展开自己，否则同地址其他端口的池成员会串进本行（如 #443 掺进 #80 成员）
        siblings = siblings_by_addr.get(normalized) or [virtual] if not _has_vs_port(virtual) else [virtual]
        # 未命中任何域名的 VIP 也保留：域名与内外网留空，下一跳照常展开（空串天然不命中外网分组）
        fqdn_wideips = [(f, index.wideips_by_fqdn.get(f, [])) for f in sorted(fqdns)]
        fqdn_wideips = [(f, w) for f, w in fqdn_wideips if w] or [("", [])]
        for fqdn, wideips in fqdn_wideips:
            # 域名展示名取 wideip 名（内存 domain 无 ci 关联，软资产行的 fqdn 靠 ci.name 会是空）；无域名分支 wideips 为空
            display_fqdn = (str(wideips[0].name or "").strip().rstrip(".").lower() or fqdn) if wideips else ""
            scope = _scope_for_wideips(wideips, index)
            # 精简口径：从每个候选 VS 直接取池成员作内网地址，其余软资产大表列先去掉
            for seed in siblings:
                for soft_row in _seed_soft_rows(seed, wideips, link_index):
                    # 脏池成员（0.0.0.0 / :: 不携带可达信息）不产生链路行
                    if soft_row.get("final_ip") in BOUNDARY_ZERO_ADDRESSES:
                        continue
                    rows.append(
                        {
                            "vip": normalized,
                            "vip_target": vip_target,
                            "vip_fqdn_count": len(fqdns),
                            "boundary_devices": vip_devices,
                            "fqdn": display_fqdn,
                            "asset_scope": scope,
                            "final_target": soft_row.get("final_target") or "",
                            "final_type": soft_row.get("final_type") or "",
                        }
                    )

    deduped: list[dict] = []
    seen: set[tuple] = set()
    for row in rows:
        key = (row["vip"], row["fqdn"], row["final_target"])
        if key not in seen:
            seen.add(key)
            deduped.append(row)
    deduped.sort(key=lambda row: (row["boundary_devices"], row["vip"], row["fqdn"], row["final_target"]))
    return _filter_boundary_rows(deduped, params)


def _normalize_params(params: dict) -> dict:
    """查询参数归一：三个过滤参数都 strip，空串视为不过滤。"""
    return {key: str(params.get(key) or "").strip() for key in ("search", "scope", "boundary_device")}


def _filter_boundary_rows(rows: list[dict], params: dict) -> list[dict]:
    """过滤：``search`` 匹配 VIP（地址或 ``地址#端口``）/ 域名 / 内网地址；其余参数保留解析但不参与过滤。"""
    params = _normalize_params(params)
    term = params.get("search").lower()
    if term:
        rows = [row for row in rows if term in row["vip"].lower() or term in row["vip_target"].lower() or term in row["fqdn"].lower() or term in row["final_target"].lower()]
    return rows
