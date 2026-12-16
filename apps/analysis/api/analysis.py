"""互联网资产分析：按域名资产（DomainAsset）把 FQDN 逐层解析到最终后端地址。

2026-12 起资产驱动：域名清单与归一键（FQDN）来自 ``assets.DomainAsset``，
链路仍按配置行（GTM/LTM）实时解析，不再按 GSLB 设备触发分析并缓存
（原 ``InternetAnalysis`` 缓存已删）。页面直接列出域名资产，展开时调
``GET /api/analysis/internet-analysis/domains/<pk>/chain/`` 现算该域名
的链路；导出按域名资产过滤参数一次解析全部。

链路图、成员三种形态、IPv6 规范化与分隔符的取舍见 handbook/analysis.md
"""

from datetime import date
from io import BytesIO
from typing import Callable, cast
from urllib.parse import quote

from django.db.models import Q
from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from rest_framework import status as http_status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from assets.models import DomainAsset
from configs.models import GtmPool, GtmServer, GtmVServer, GtmWideip, LtmPool, LtmPoolMember, LtmVirtualServer
from configs.services.softasset.build import normalize_fqdn
from netops.pagination import StandardPagination

# 级联展开层数上限，防止 LTM 之间互相指向造成死循环
MAX_NESTED_DEPTH = 3

# 一行 = 一条从域名到最终后端的完整链路；为什么合并成 LLB_VS / SLB_VS / 服务器 三段，
# 见 handbook/analysis.md。字段来源见每列注释。
EXPORT_HEADERS = [
    "域名",  # GtmWideip.name
    "LLB_VS地址#端口",  # LtmVirtualServer.vs_address#vs_port
    "LLB_Rule规则",  # LtmVirtualServer.rules
    "SLB_VS地址#端口",  # 级联下一级的 LtmVirtualServer.vs_address#vs_port
    "SLB_Rule规则",  # 级联下一级的 LtmVirtualServer.rules
    "服务器地址#端口",  # 链路最后一跳的池成员地址#端口
    "负责人",  # ServerOwner.owner，按服务器地址反查
]
EXPORT_COLUMN_WIDTHS = (28, 26, 30, 26, 30, 26, 16)


def _parse_member_entry(entry) -> tuple[str, str, dict]:
    """把 GTM 池成员条目规范化为 (server_name, vs_name, 原始信息)。

    要兼容三种形态：
    - 模板解析产出：``{"server_name": ..., "vs_name": ...}``
    - **GtmPoolSaver 入库后的口径**：``{"server": ..., "vserver": ...}``
      （``_normalize_members`` 会把 key 改名，这里必须认，否则 vs_name 恒为空，
      链路在第一步就被判成「GTM 虚拟服务器未找到」）
    - 手工录入的 ``"server:vs"`` 字符串
    """
    if isinstance(entry, dict):
        server_name = str(entry.get("server_name") or entry.get("server") or "")
        vs_name = str(entry.get("vs_name") or entry.get("vserver") or entry.get("virtual_server") or "")
        # 缺哪一半就用 "server:vs" 形式的 name 补哪一半
        if not server_name or not vs_name:
            left, _, right = str(entry.get("name") or "").partition(":")
            server_name = server_name or left
            vs_name = vs_name or right
        return server_name, vs_name, entry
    raw = str(entry or "")
    server_name, _, vs_name = raw.partition(":")
    return server_name, vs_name, {}


def _normalize_ip(value) -> str:
    """把地址规范化为可比较形式。委托给 ``netops.utils.ip.canon_ip_or_lower``。

    两边字段类型不同：``GtmVServer.ip_address`` 是 GenericIPAddressField，Django 会
    规范化（小写 + 压缩）；而 ``LtmVirtualServer.vs_address`` 是 CharField，原样存。
    直接按字符串比较时，``2001:DB8::1`` / ``2001:0db8::1`` / 展开写法都匹配不上
    同一个地址，IPv6 的链路就会断在"找不到对应的 LLB 虚拟服务器"。
    """
    from netops.utils.ip import canon_ip_or_lower

    return canon_ip_or_lower(value)


# 分隔符用 "#" 不用 ":"（IPv6 自带冒号会分不清端口）；前端 TARGET_SEPARATOR 必须一致
TARGET_SEPARATOR = "#"


def _join_ip_port(ip: str | None, port: str | None) -> str:
    """拼成 "地址#端口"，端口缺失时只返回地址"""
    if not ip:
        return ""
    return f"{ip}{TARGET_SEPARATOR}{port}" if port else ip


class _AssetIndex:
    """一次分析内复用的内存索引，避免逐条查库"""

    def __init__(self) -> None:
        self.vservers: dict[tuple[str, str], GtmVServer] = {}
        for vserver in GtmVServer.objects.select_related("server").all():
            self.vservers.setdefault((vserver.server.name, vserver.name), vserver)

        self.ltm_virtuals: dict[tuple[str, str], list[LtmVirtualServer]] = {}
        for virtual in LtmVirtualServer.objects.select_related("device").all():
            key = (_normalize_ip(virtual.vs_address), virtual.vs_port or "")
            self.ltm_virtuals.setdefault(key, []).append(virtual)

        # 池与成员都按「设备 + 池名」索引：不同设备上可以有同名池，
        # 只按 pool_name 索引会把它们的成员混到一起
        self.ltm_pool_members: dict[tuple[int, str], list[LtmPoolMember]] = {}
        for member in LtmPoolMember.objects.all():
            self.ltm_pool_members.setdefault((member.device_id, member.pool_name), []).append(member)

        # 池存对象而不是存在性集合：软资产大表每级要带池的负载模式与监控列表
        self.ltm_pools: dict[tuple[int, str], LtmPool] = {(pool.device_id, pool.name): pool for pool in LtmPool.objects.all()}

    def find_vserver(self, server_name: str, vs_name: str) -> GtmVServer | None:
        return self.vservers.get((server_name, vs_name))

    def find_ltm_virtual(self, ip: str | None, port: str | None) -> LtmVirtualServer | None:
        """按 IP:端口 找 LTM 虚拟服务器（同名时取 pk 最小的一条）"""
        if not ip:
            return None
        normalized = _normalize_ip(ip)
        candidates = self.ltm_virtuals.get((normalized, port or ""), [])
        if not candidates and port:
            # 端口为空或写法不一致时，退化为只按地址匹配
            candidates = [v for (addr, _), items in self.ltm_virtuals.items() if addr == normalized for v in items]
        if not candidates:
            return None
        return sorted(candidates, key=lambda v: v.pk)[0]


def _expand_ltm_virtual(virtual: LtmVirtualServer, index: _AssetIndex, depth: int) -> dict:
    """展开 LTM 虚拟服务器 → 池 → 成员，成员继续级联查下层虚拟服务器"""
    pool = index.ltm_pools.get((virtual.device_id, virtual.pool)) if virtual.pool else None
    node: dict = {
        "device": virtual.device.hostname,
        "name": virtual.name,
        "vs_address": virtual.vs_address,
        "vs_port": virtual.vs_port or "",
        "status": virtual.status,
        "protocol": virtual.protocol or "",
        "mask": virtual.mask or "",
        "source": virtual.source or "",
        "snat_type": virtual.snat_type or "",
        "snat_pool": virtual.snat_pool or "",
        "persist": virtual.persist or "",
        "profiles": [str(item) for item in (virtual.profiles or [])],
        "rules": [str(rule) for rule in (virtual.rules or [])],
        "is_active": virtual.is_active,
        "pool": virtual.pool or "",
        "pool_found": pool is not None,
        "pool_mode": pool.mode if pool else "",
        "pool_monitors": list(pool.monitors or []) if pool else [],
        "members": [],
    }

    if not virtual.pool:
        return node

    for member in index.ltm_pool_members.get((virtual.device_id, virtual.pool), []):
        member_node: dict = {
            "name": member.name,
            "address": member.address or "",
            "port": member.port or "",
            "ip_port": _join_ip_port(member.address, member.port),
            "nested": None,
            "matched_ip_port": "",
        }
        if depth > 0 and member.address:
            nested = index.find_ltm_virtual(member.address, member.port)
            if nested:
                # 找到下层虚拟服务器 → 按需求返回该成员自身的 IP:端口
                member_node["nested"] = _expand_ltm_virtual(nested, index, depth - 1)
                member_node["matched_ip_port"] = member_node["ip_port"]
        node["members"].append(member_node)

    return node


def _fqdn_wideips(fqdn: str) -> list[GtmWideip]:
    """该 FQDN 在所有设备上的 WideIP 行（按归一域名匹配，主机名序）。"""
    key = normalize_fqdn(fqdn)
    if not key:
        return []
    return [wideip for wideip in GtmWideip.objects.select_related("device").order_by("device__hostname", "name", "rtype", "pk") if normalize_fqdn(wideip.name) == key]


def analyze_domain(domain: DomainAsset, index: _AssetIndex | None = None) -> dict:
    """解析一个域名资产（FQDN）在所有设备上的互联网资产链路。

    ``index`` 可注入：导出多个域名时复用一次构建的索引，避免逐域名全表扫。
    结果结构与旧按设备分析一致（wideips → pools → members → vserver/ltm），
    ``build_path_rows`` 两种来源通吃。
    """
    index = index or _AssetIndex()
    wideips = _fqdn_wideips(domain.fqdn)
    pool_names = {name for wideip in wideips for name in wideip.pool_names}
    device_ids = {wideip.device_id for wideip in wideips}
    # 池按「设备 + 池名」取：域名跨设备时不同设备可以有同名池
    pools_by_key: dict[tuple[int, str], GtmPool] = {}
    if pool_names:
        pools_by_key = {(pool.device_id, pool.name): pool for pool in GtmPool.objects.filter(device_id__in=device_ids, name__in=pool_names)}
    # GTM 服务器字段（数据中心 / 监控 / 产品类型）按 (设备, server 名) 取，软资产大表要用
    server_info: dict[tuple[int, str], dict] = {}
    if device_ids:
        info_rows = GtmServer.objects.filter(device_id__in=device_ids).values_list("device_id", "name", "datacenter", "monitor", "server_type")
        for sdev, sname, sdc, smon, stype in info_rows:
            server_info[(sdev, sname)] = {"datacenter": sdc or "", "monitor": smon or "", "server_type": stype or ""}

    result: dict = {
        "id": domain.pk,
        "fqdn": domain.fqdn,
        "rtypes": list(domain.rtypes or []),
        "devices": list(domain.devices or []),
        "wideips": [],
    }

    for wideip in wideips:
        wideip_node: dict = {
            "id": wideip.pk,
            "name": wideip.name,
            "rtype": wideip.rtype,
            "lb_mode": wideip.lb_mode,
            "device_hostname": wideip.device.hostname,
            "is_active": wideip.is_active,
            # pool_names 归一了 pools 的两种历史形态（纯池名 / {name,order,ratio}）
            "pool_count": len(wideip.pool_names),
            "pools": [],
        }

        # pool_entries 带 wideip 池条目自身的权重（order / ratio；老数据为 None）
        for entry in wideip.pool_entries():
            pool_name = entry["name"]
            pool_node: dict = {
                "name": pool_name,
                "found": False,
                "order": entry.get("order"),
                "ratio": entry.get("ratio"),
                "lb_mode": "",
                "alternate_mode": "",
                "fallback_mode": "",
                "fallback_ip": "",
                "ttl": None,
                "monitor": [],
                "is_active": None,
                "members": [],
            }
            pool = pools_by_key.get((wideip.device_id, pool_name))
            if pool:
                pool_node["found"] = True
                pool_node["lb_mode"] = pool.lb_mode
                pool_node["alternate_mode"] = pool.alternate_mode
                pool_node["fallback_mode"] = pool.fallback_mode
                pool_node["fallback_ip"] = str(pool.fallback_ip) if pool.fallback_ip else ""
                pool_node["ttl"] = pool.ttl
                pool_node["monitor"] = list(pool.monitor or [])
                pool_node["is_active"] = pool.is_active
                for member_entry in pool.members or []:
                    server_name, vs_name, raw = _parse_member_entry(member_entry)
                    info = server_info.get((wideip.device_id, server_name), {})
                    member_node: dict = {
                        "server_name": server_name,
                        "vs_name": vs_name,
                        "member_ref": f"{server_name}:{vs_name}" if (server_name or vs_name) else "",
                        "state": raw.get("member_status", "") if isinstance(raw, dict) else "",
                        # 双轨同 lb_chain：入库形态是 Saver 归一后的键，手工 payload / 旧模板给 member_* 前缀
                        "member_status": str(raw.get("status") or raw.get("member_status") or "") if isinstance(raw, dict) else "",
                        "member_monitor": str(raw.get("monitor") or raw.get("member_monitor") or "") if isinstance(raw, dict) else "",
                        "order": raw.get("order", raw.get("member_order")) if isinstance(raw, dict) else None,
                        "ratio": raw.get("ratio", raw.get("member_ratio")) if isinstance(raw, dict) else None,
                        "server_datacenter": info.get("datacenter", ""),
                        "server_monitor": info.get("monitor", ""),
                        "server_type": info.get("server_type", ""),
                        "status": "",
                        "message": "",
                        "vserver": None,
                        "ltm": None,
                        "fallback_ip_port": "",
                    }

                    vserver = index.find_vserver(server_name, vs_name)
                    if not vserver:
                        # 第一步：没找到 GTM 虚拟服务器
                        member_node["status"] = "vserver_not_found"
                        member_node["message"] = "未找到"
                        pool_node["members"].append(member_node)
                        continue

                    member_node["vserver"] = {
                        "id": vserver.pk,
                        "name": vserver.name,
                        "server_name": vserver.server.name,
                        "ip_address": vserver.ip_address or "",
                        "port": vserver.port or "",
                        "monitor": vserver.monitor or "",
                        "enabled": vserver.enabled,
                    }

                    # 第二步：用 vserver 的 IP:端口 找 LTM 虚拟服务器
                    virtual = index.find_ltm_virtual(vserver.ip_address, vserver.port)
                    if not virtual:
                        member_node["status"] = "ltm_not_found"
                        member_node["message"] = "未匹配到 LTM 虚拟服务器"
                        member_node["fallback_ip_port"] = _join_ip_port(vserver.ip_address, vserver.port)
                        pool_node["members"].append(member_node)
                        continue

                    # 第三步：展开 LTM 池与成员，并对成员继续级联
                    member_node["status"] = "resolved"
                    member_node["ltm"] = _expand_ltm_virtual(virtual, index, MAX_NESTED_DEPTH - 1)
                    pool_node["members"].append(member_node)

            wideip_node["pools"].append(pool_node)

        result["wideips"].append(wideip_node)

    return result


def _filter_domains(params) -> list[DomainAsset]:
    """按域名资产列表接口同款参数过滤：search（fqdn/ci_id/name）/ device / inconsistent。"""
    qs = DomainAsset.objects.select_related("ci").order_by("fqdn")
    if params.get("inconsistent") in ("true", "false"):
        qs = qs.filter(inconsistent=params["inconsistent"] == "true")
    if params.get("device"):
        qs = qs.filter(devices__contains=[params["device"]])
    term = (params.get("search") or "").strip()
    if term:
        qs = qs.filter(Q(fqdn__icontains=term) | Q(ci__ci_id__icontains=term) | Q(ci__name__icontains=term))
    return list(qs)


@api_view(["GET"])
def internet_analysis_domain_chain(request, pk: int):
    """按域名资产解析链路: GET /api/analysis/internet-analysis/domains/<pk>/chain/

    每次现算（单个域名只涉及少量配置行，无需缓存），负责人现查——配置或
    负责人改了立刻反映到页面。
    """
    domain = DomainAsset.objects.filter(pk=pk).first()
    if domain is None:
        return Response({"error": "域名资产不存在"}, status=http_status.HTTP_404_NOT_FOUND)
    domain = cast(DomainAsset, domain)
    result = analyze_domain(domain)
    return Response(
        {
            "id": domain.pk,
            "fqdn": domain.fqdn,
            "rtypes": list(domain.rtypes or []),
            "devices": list(domain.devices or []),
            "wideip_count": len(result["wideips"]),
            "rows": build_path_rows(result),
        }
    )


# 扁平化：一行 = 一条从 WideIP 到最终后端的完整链路


def _member_sort_key(member: dict) -> tuple[int, int]:
    """池成员按 order 排序，没有 order 的排最后"""
    order = member.get("order")
    return (0, order) if isinstance(order, int) else (1, 0)


def _note(*parts) -> str:
    return " · ".join(str(part) for part in parts if part)


def _walk_ltm_paths(node: dict, prefix: list[tuple[dict, dict | None]]) -> list[list[tuple[dict, dict | None]]]:
    """沿 LTM 子树走到叶子，返回所有路径。

    每条路径逐级记录 ``(虚拟服务器节点, 指向下一级的池成员)``，调用方就能按级取字段
    （第 0 级 = LLB，第 1 级 = SLB）。某级没有成员时该虚拟服务器自己就是终点，
    成员为 ``None``。
    """
    members = node.get("members") or []
    if not members:
        return [[*prefix, (node, None)]]

    paths: list[list[tuple[dict, dict | None]]] = []
    for member in members:
        step = (node, member)
        if member.get("nested"):
            paths.extend(_walk_ltm_paths(member["nested"], [*prefix, step]))
        else:
            paths.append([*prefix, step])
    return paths


def _ltm_rules(path: list[tuple[dict, dict | None]], index: int) -> str:
    """取路径第 index 级虚拟服务器的 iRules，多条用逗号连接"""
    if index >= len(path):
        return ""
    node, _ = path[index]
    return ", ".join(str(rule) for rule in (node.get("rules") or []))


def _final_target(row: dict) -> tuple[str, str]:
    """链路最后一跳的 (地址, 端口)。

    两级链路取 SLB 的池成员，一级链路取 LLB 的池成员；链路中断（没有对应的 LTM
    虚拟服务器）时回退到 GTM 虚拟服务器——那种情况下它的地址就是最终地址。
    """
    for address_key, port_key in (
        ("slb_member_address", "slb_member_port"),
        ("llb_member_address", "llb_member_port"),
        ("gtm_ip", "gtm_port"),
    ):
        address = row.get(address_key) or ""
        if address:
            return str(address), str(row.get(port_key) or "")
    return "", ""


def _final_ip(row: dict) -> str:
    """只取链路最后的 IP，用于反查负责人"""
    return _final_target(row)[0]


def _load_owner_index() -> dict[str, str]:
    """规范化 IP -> 负责人。

    只取启用的记录；两边都过 ``_normalize_ip``，否则 ``2001:DB8::1`` 这类写法
    与实际入库的压缩形式对不上。
    """
    from assets.models import ServerOwner

    return {_normalize_ip(item.ip): item.owner for item in ServerOwner.objects.filter(status="enabled") if item.owner}


def _ltm_columns(path: list[tuple[dict, dict | None]], index: int) -> tuple[str, str, str, str]:
    """取路径第 index 级的 (虚拟服务器地址, 端口, 池成员地址, 池成员端口)"""
    if index >= len(path):
        return ("", "", "", "")
    node, member = path[index]
    if member is None:
        # 该级没有池成员，虚拟服务器自己就是终点
        return (str(node.get("vs_address") or ""), str(node.get("vs_port") or ""), "", "")
    return (
        str(node.get("vs_address") or ""),
        str(node.get("vs_port") or ""),
        str(member.get("address") or ""),
        str(member.get("port") or ""),
    )


def _blank_row(wideip: dict) -> dict:
    return {
        "wideip": wideip.get("name") or "",
        "rtype": wideip.get("rtype") or "",
        "gtm_ip": "",
        "gtm_port": "",
        "llb_address": "",
        "llb_port": "",
        "llb_rules": "",
        "llb_member_address": "",
        "llb_member_port": "",
        "slb_address": "",
        "slb_port": "",
        "slb_rules": "",
        "slb_member_address": "",
        "slb_member_port": "",
        "owner": "",
        "note": "",
    }


def _member_path_rows(wideip: dict, member: dict) -> list[dict]:
    """单个 GTM 池成员展开成 1..N 行（LTM 分叉时一条成员对应多行）"""
    status = member.get("status") or ""

    def _base() -> dict:
        row = _blank_row(wideip)
        vserver = member.get("vserver")
        if vserver:
            row["gtm_ip"] = str(vserver.get("ip_address") or "")
            row["gtm_port"] = str(vserver.get("port") or "")
        return row

    # ① GTM 虚拟服务器缺失：链路在此中断
    if status == "vserver_not_found":
        row = _base()
        row["note"] = "GTM 虚拟服务器未找到"
        return [row]

    # ② 无对应 LTM 虚拟服务器：GTM VS 的地址即最终地址，LTM 两段留空
    if status == "ltm_not_found":
        row = _base()
        row["note"] = _note("无对应 LTM 虚拟服务器", "GTM 虚拟服务器地址即最终地址")
        return [row]

    # ③ 解析成功：LTM 子树的每条路径各占一行
    ltm = member.get("ltm")
    paths = _walk_ltm_paths(ltm, []) if ltm else []
    if not paths:
        return [_base()]

    rows: list[dict] = []
    for path in paths:
        row = _base()
        (row["llb_address"], row["llb_port"], row["llb_member_address"], row["llb_member_port"]) = _ltm_columns(path, 0)
        (row["slb_address"], row["slb_port"], row["slb_member_address"], row["slb_member_port"]) = _ltm_columns(path, 1)
        row["llb_rules"] = _ltm_rules(path, 0)
        row["slb_rules"] = _ltm_rules(path, 1)
        notes = []
        if len(path) < 2:
            notes.append("仅一级 LTM")
        elif len(path) > 2:
            # 表格只留两级，更深的级联在这里说明，避免信息凭空消失
            notes.append(f"还有 {len(path) - 2} 层级联未展开")
        row["note"] = _note(*notes)
        rows.append(row)
    return rows


def build_path_rows(result: dict, owner_index: dict[str, str] | None = None) -> list[dict]:
    """把 analyze_domain 的结果扁平化成「一行一条链路」的表格行。

    列固定为 GTM 四列 + LTM 两级（LLB / SLB）各 5 列 + 负责人 + 说明。

    负责人按链路最后的 IP 反查 ``ServerOwner``。这里不把它写进任何缓存，而是
    出表时现查：改了负责人不必刷新就有。``owner_index`` 可注入，便于测试与
    批量导出复用。
    """
    if owner_index is None:
        owner_index = _load_owner_index()

    rows: list[dict] = []

    for wideip in result.get("wideips", []):
        for pool in wideip.get("pools", []):
            members = sorted(pool.get("members") or [], key=_member_sort_key)
            if not members:
                # 池没有成员时也保留一行，避免这条记录从表里凭空消失
                row = _blank_row(wideip)
                row["note"] = "该池没有成员" if pool.get("found") else "池未找到"
                rows.append(row)
                continue

            for member in members:
                rows.extend(_member_path_rows(wideip, member))

    for row in rows:
        # final_ip 只用于反查负责人（以及给前端做同一份映射），不进导出列
        row["final_ip"] = _final_ip(row)
        row["owner"] = owner_index.get(_normalize_ip(row["final_ip"]), "")

    return rows


@api_view(["GET"])
def internet_analysis_export(request):
    """导出域名资产链路为 xlsx: GET /api/analysis/internet-analysis/export/

    过滤参数与域名资产列表一致（search / device / inconsistent）；手动低频
    操作，全量解析一次构建索引、逐域名展开。
    """
    domains = _filter_domains(request.query_params)

    index = _AssetIndex()
    owner_index = _load_owner_index()

    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:
        sheet = workbook.create_sheet()
    sheet.title = "互联网资产分析"
    sheet.append(EXPORT_HEADERS)
    for domain in domains:
        result = analyze_domain(domain, index)
        for row in build_path_rows(result, owner_index):
            sheet.append(
                [
                    row["wideip"],
                    _join_ip_port(row["llb_address"], row["llb_port"]),
                    row["llb_rules"],
                    _join_ip_port(row["slb_address"], row["slb_port"]),
                    row["slb_rules"],
                    _join_ip_port(*_final_target(row)),
                    row["owner"],
                ]
            )
    # 列宽跟着表头走：写死 "ABCDEFGHIJKLM" 在加列时会静默少设宽度
    for column, width in enumerate(EXPORT_COLUMN_WIDTHS, start=1):
        cast(Worksheet, sheet).column_dimensions[get_column_letter(column)].width = width

    buffer = BytesIO()
    workbook.save(buffer)

    filename = "internet-assets.xlsx"
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response


# 软资产全字段大表（internet-asset-soft）：一行 = 一条完整链路，字段全量口径。
# CI 走域名资产列表接口；设备名 / is_active / mask / SNAT 等后端保留、前端不展示；
# 地址与端口合并成 "地址#端口" 的 *_target 字段。列口径见 handbook/analysis.md。

SOFT_LEVEL_COUNT = MAX_NESTED_DEPTH  # L1=LLB、L2=SLB、L3=三级级联，与展开上限一致


def _load_owner_records() -> dict[str, dict]:
    """规范化 IP -> 负责人记录（含停用）：大表要区分「未登记」与「停用」。"""
    from assets.models import ServerOwner

    return {_normalize_ip(item.ip): {"owner": item.owner, "hostname": item.hostname, "status": item.status} for item in ServerOwner.objects.all()}


def _empty_level_fields(level: int) -> dict:
    """第 level 级 LTM 的空占位字段（链路没到这一级时用）"""
    prefix = f"l{level}"
    fields: dict = {
        f"{prefix}_{key}": ""
        for key in (
            "device_hostname",
            "name",
            "address",
            "port",
            "target",
            "mask",
            "protocol",
            "status",
            "source",
            "snat_type",
            "snat_pool",
            "persist",
            "pool_name",
            "pool_mode",
            "member_name",
            "member_address",
            "member_port",
            "member_target",
        )
    }
    fields.update(
        {
            f"{prefix}_profiles": [],
            f"{prefix}_rules": [],
            f"{prefix}_pool_monitors": [],
            f"{prefix}_is_active": None,
            f"{prefix}_pool_found": None,
            f"{prefix}_matched": False,
        }
    )
    return fields


def _level_fields(level: int, node: dict | None, member: dict | None) -> dict:
    """取路径第 level 级（从 1 起）的 LTM 全字段；node 为空时给空占位。

    ``node`` / ``member`` 来自 ``_walk_ltm_paths`` 的 (虚拟服务器, 指向下一级的成员) 对。
    """
    fields = _empty_level_fields(level)
    if node is None:
        return fields
    prefix = f"l{level}"
    address = str(node.get("vs_address") or "")
    port = str(node.get("vs_port") or "")
    member_address = str(member.get("address") or "") if member else ""
    member_port = str(member.get("port") or "") if member else ""
    fields.update(
        {
            f"{prefix}_device_hostname": str(node.get("device") or ""),
            f"{prefix}_name": str(node.get("name") or ""),
            f"{prefix}_address": address,
            f"{prefix}_port": port,
            f"{prefix}_target": _join_ip_port(address, port),
            f"{prefix}_mask": str(node.get("mask") or ""),
            f"{prefix}_protocol": str(node.get("protocol") or ""),
            f"{prefix}_status": str(node.get("status") or ""),
            f"{prefix}_source": str(node.get("source") or ""),
            f"{prefix}_snat_type": str(node.get("snat_type") or ""),
            f"{prefix}_snat_pool": str(node.get("snat_pool") or ""),
            f"{prefix}_persist": str(node.get("persist") or ""),
            f"{prefix}_profiles": [str(item) for item in (node.get("profiles") or [])],
            f"{prefix}_rules": [str(rule) for rule in (node.get("rules") or [])],
            f"{prefix}_is_active": node.get("is_active"),
            f"{prefix}_pool_name": str(node.get("pool") or ""),
            f"{prefix}_pool_found": bool(node.get("pool_found")),
            f"{prefix}_pool_mode": str(node.get("pool_mode") or ""),
            f"{prefix}_pool_monitors": [str(item) for item in (node.get("pool_monitors") or [])],
            f"{prefix}_member_name": str(member.get("name") or "") if member else "",
            f"{prefix}_member_address": member_address,
            f"{prefix}_member_port": member_port,
            f"{prefix}_member_target": _join_ip_port(member_address, member_port),
            f"{prefix}_matched": bool(member and member.get("nested")),
        }
    )
    return fields


def _blank_soft_row(wideip: dict) -> dict:
    """大表空行骨架：域名段 + GTM 池/成员段 + 三级 LTM 段 + 终点/负责人/说明"""
    row: dict = {
        "fqdn": "",
        "wideip": wideip.get("name") or "",
        "rtype": wideip.get("rtype") or "",
        "wideip_lb_mode": wideip.get("lb_mode") or "",
        "device_hostname": wideip.get("device_hostname") or "",
        "wideip_is_active": wideip.get("is_active"),
        "pool_order": None,
        "pool_ratio": None,
        "pool_name": "",
        "pool_found": None,
        "pool_lb_mode": "",
        "pool_alternate_mode": "",
        "pool_fallback_mode": "",
        "pool_fallback_ip": "",
        "pool_ttl": None,
        "pool_monitors": [],
        "pool_is_active": None,
        "member_order": None,
        "member_ratio": None,
        "member_status": "",
        "member_monitor": "",
        "member_ref": "",
        "gtm_server": "",
        "gtm_datacenter": "",
        "gtm_server_monitor": "",
        "gtm_server_type": "",
        "gtm_vs_name": "",
        "gtm_vs_found": False,
        "gtm_ip": "",
        "gtm_port": "",
        "gtm_target": "",
        "gtm_vs_monitor": "",
        "gtm_vs_enabled": None,
        "final_ip": "",
        "final_target": "",
        "final_type": "",
        "owner": "",
        "owner_hostname": "",
        "owner_status": "",
        "note": "",
        "depth": 0,
    }
    for level in range(1, SOFT_LEVEL_COUNT + 1):
        row.update(_empty_level_fields(level))
    return row


def _fill_pool_fields(row: dict, pool: dict) -> None:
    """GTM 池段字段（含 wideip 池条目自身的 order / ratio）"""
    row["pool_order"] = pool.get("order")
    row["pool_ratio"] = pool.get("ratio")
    row["pool_name"] = str(pool.get("name") or "")
    row["pool_found"] = bool(pool.get("found"))
    row["pool_lb_mode"] = str(pool.get("lb_mode") or "")
    row["pool_alternate_mode"] = str(pool.get("alternate_mode") or "")
    row["pool_fallback_mode"] = str(pool.get("fallback_mode") or "")
    row["pool_fallback_ip"] = str(pool.get("fallback_ip") or "")
    row["pool_ttl"] = pool.get("ttl")
    row["pool_monitors"] = [str(item) for item in (pool.get("monitor") or [])]
    row["pool_is_active"] = pool.get("is_active")


def _fill_member_fields(row: dict, member: dict) -> None:
    """GTM 成员段字段 + 成员定位到的 GTM 服务器 / 虚拟服务器字段"""
    row["member_order"] = member.get("order")
    row["member_ratio"] = member.get("ratio")
    row["member_status"] = str(member.get("member_status") or "")
    row["member_monitor"] = str(member.get("member_monitor") or "")
    row["member_ref"] = str(member.get("member_ref") or "")
    row["gtm_datacenter"] = str(member.get("server_datacenter") or "")
    row["gtm_server_monitor"] = str(member.get("server_monitor") or "")
    row["gtm_server_type"] = str(member.get("server_type") or "")
    vserver = member.get("vserver")
    if vserver:
        row["gtm_vs_found"] = True
        row["gtm_server"] = str(vserver.get("server_name") or "")
        row["gtm_vs_name"] = str(vserver.get("name") or "")
        row["gtm_ip"] = str(vserver.get("ip_address") or "")
        row["gtm_port"] = str(vserver.get("port") or "")
        row["gtm_target"] = _join_ip_port(row["gtm_ip"], row["gtm_port"])
        row["gtm_vs_monitor"] = str(vserver.get("monitor") or "")
        row["gtm_vs_enabled"] = vserver.get("enabled")


def _soft_member_rows(wideip: dict, pool: dict, member: dict) -> list[dict]:
    """单个 GTM 池成员展开成 1..N 行（LTM 分叉时每条路径各占一行）"""
    status = member.get("status") or ""

    def _base() -> dict:
        row = _blank_soft_row(wideip)
        _fill_pool_fields(row, pool)
        _fill_member_fields(row, member)
        return row

    # ① GTM 虚拟服务器缺失：链路在此中断
    if status == "vserver_not_found":
        row = _base()
        row["note"] = "GTM 虚拟服务器未找到"
        return [row]

    # ② 无对应 LTM 虚拟服务器：GTM VS 的地址即最终地址
    if status == "ltm_not_found":
        row = _base()
        row["note"] = _note("无对应 LTM 虚拟服务器", "GTM 虚拟服务器地址即最终地址")
        row["final_target"] = row["gtm_target"]
        row["final_ip"] = row["gtm_ip"]
        row["final_type"] = "gtm_vip"
        return [row]

    # ③ 解析成功：LTM 子树的每条路径各占一行，终点取路径最后一级的池成员
    ltm = member.get("ltm")
    paths = _walk_ltm_paths(ltm, []) if ltm else []
    if not paths:
        row = _base()
        row["note"] = "LTM 子树为空"
        return [row]

    rows: list[dict] = []
    for path in paths:
        row = _base()
        for level_index in range(SOFT_LEVEL_COUNT):
            node, step = path[level_index] if level_index < len(path) else (None, None)
            row.update(_level_fields(level_index + 1, node, step))
        last_node, last_member = path[-1]
        if last_member is not None:
            address = str(last_member.get("address") or "")
            row["final_target"] = _join_ip_port(address, str(last_member.get("port") or ""))
            row["final_type"] = "server"
        else:
            address = str(last_node.get("vs_address") or "")
            row["final_target"] = _join_ip_port(address, str(last_node.get("vs_port") or ""))
            row["final_type"] = "vs"
        row["final_ip"] = address
        row["depth"] = len(path)
        rows.append(row)
    return rows


def build_soft_rows(result: dict, owner_records: dict[str, dict] | None = None) -> list[dict]:
    """把 analyze_domain 的结果扁平成「一行一条完整链路」的全字段大表行。

    与 ``build_path_rows`` 的差别：LTM 三级同构列（l1/l2/l3）、终点按路径最后一级
    的池成员取（多层链路不再是中间 VS 地址）、负责人带 hostname/status（含停用）。
    ``owner_records`` 可注入，便于测试与批量导出复用。
    """
    if owner_records is None:
        owner_records = _load_owner_records()

    rows: list[dict] = []
    for wideip in result.get("wideips", []):
        for pool in wideip.get("pools", []):
            members = sorted(pool.get("members") or [], key=_member_sort_key)
            if not members:
                # 池没有成员时也保留一行，避免这条记录从表里凭空消失
                row = _blank_soft_row(wideip)
                _fill_pool_fields(row, pool)
                row["note"] = "该池没有成员" if pool.get("found") else "池未找到"
                rows.append(row)
                continue
            for member in members:
                rows.extend(_soft_member_rows(wideip, pool, member))

    for row in rows:
        record = owner_records.get(_normalize_ip(row["final_ip"]), {}) if row["final_ip"] else {}
        row["owner"] = record.get("owner", "")
        row["owner_hostname"] = record.get("hostname", "")
        row["owner_status"] = record.get("status", "")
    return rows


@api_view(["GET"])
def internet_analysis_soft(request):
    """软资产全字段大表: GET /api/analysis/internet-analysis-soft/?search=&device=&inconsistent=

    与导出同款全量解析（一次索引 + 逐域名展开），内存分页返回扁平宽表；
    行是全量口径（设备名 / is_active / mask / SNAT 等也保留），前端按需展示。
    """
    domains = _filter_domains(request.query_params)

    index = _AssetIndex()
    owner_records = _load_owner_records()

    rows: list[dict] = []
    for domain in domains:
        result = analyze_domain(domain, index)
        for row in build_soft_rows(result, owner_records):
            row["fqdn"] = domain.fqdn
            rows.append(row)

    paginator = StandardPagination()
    page = paginator.paginate_queryset(rows, request)
    return paginator.get_paginated_response(page)


# 软资产大表导出：列序与前端 internet-asset-soft.vue 的展示列一致；表头 / 行值 /
# 列宽同出一份 spec，加列不会漏设宽度。CI / 设备名 / is_active / mask / SNAT 不进
# 导出（与页面展示口径一致，字段仍在接口响应里保留）。

#: LTM 每级导出的同构字段：(行字段名, 表头标签, 列宽)
_LEVEL_EXPORT_FIELDS = (
    ("name", "VS名", 18),
    ("target", "VS地址#端口", 22),
    ("protocol", "协议", 8),
    ("status", "VS状态", 10),
    ("source", "源地址", 14),
    ("persist", "会话保持", 14),
    ("profiles", "Profile", 26),
    ("rules", "iRule", 26),
    ("pool_name", "池名", 20),
    ("pool_mode", "池算法", 12),
    ("pool_monitors", "池监控", 18),
    ("member_name", "成员名", 18),
    ("member_target", "成员地址#端口", 22),
)

_LEVEL_LIST_KEYS = ("profiles", "rules", "pool_monitors")


def _fmt_int(value) -> str:
    """整数列格式化：None 输出空串"""
    return "" if value is None else str(value)


def _fmt_bool(value) -> str:
    """布尔位格式化：None 空、True 启用、False 停用"""
    return "" if value is None else ("启用" if value else "停用")


def _fmt_list(value) -> str:
    """列表字段顿号连接"""
    return "、".join(str(item) for item in (value or []))


def _fmt_matched(value) -> str:
    """级联标记：命中下一级输出「已级联」"""
    return "已级联" if value else ""


def _fmt_final_type(value) -> str:
    """终点类型 → 展示文案"""
    return {"server": "真实服务器", "vs": "中间 VS", "gtm_vip": "GTM VIP"}.get(str(value or ""), "")


def _fmt_owner_status(value) -> str:
    """负责人记录状态 → 展示文案"""
    return {"enabled": "启用", "disabled": "停用"}.get(str(value or ""), "")


def _level_export_extractor(level: str, key: str) -> Callable[[dict], str]:
    """第 level 级字段的行值提取（工厂绑定行键，避免闭包串级）"""
    row_key = f"{level}_{key}"
    if key == "matched":
        return lambda row: _fmt_matched(row.get(row_key))
    if key in _LEVEL_LIST_KEYS:
        return lambda row: _fmt_list(row.get(row_key))
    return lambda row: str(row.get(row_key) or "")


def _build_soft_export_columns() -> list[tuple[str, Callable[[dict], str], int]]:
    """导出列 spec：(表头, 行值提取, 列宽)，按前端页面列序"""
    columns: list[tuple[str, Callable[[dict], str], int]] = [
        ("域名", lambda row: str(row.get("wideip") or ""), 26),
        ("记录类型", lambda row: str(row.get("rtype") or ""), 10),
        ("WideIP算法", lambda row: str(row.get("wideip_lb_mode") or ""), 14),
        ("池Order", lambda row: _fmt_int(row.get("pool_order")), 8),
        ("池Ratio", lambda row: _fmt_int(row.get("pool_ratio")), 8),
        ("池名", lambda row: str(row.get("pool_name") or ""), 20),
        ("池算法", lambda row: str(row.get("pool_lb_mode") or ""), 14),
        ("池备选", lambda row: str(row.get("pool_alternate_mode") or ""), 14),
        ("池回退", lambda row: str(row.get("pool_fallback_mode") or ""), 14),
        ("回退IP", lambda row: str(row.get("pool_fallback_ip") or ""), 16),
        ("池TTL", lambda row: _fmt_int(row.get("pool_ttl")), 8),
        ("池监控", lambda row: _fmt_list(row.get("pool_monitors")), 16),
        ("成员Order", lambda row: _fmt_int(row.get("member_order")), 9),
        ("成员Ratio", lambda row: _fmt_int(row.get("member_ratio")), 9),
        ("成员状态", lambda row: str(row.get("member_status") or ""), 10),
        ("成员监控", lambda row: str(row.get("member_monitor") or ""), 12),
        ("GTM Server", lambda row: str(row.get("gtm_server") or ""), 16),
        ("数据中心", lambda row: str(row.get("gtm_datacenter") or ""), 12),
        ("Server监控", lambda row: str(row.get("gtm_server_monitor") or ""), 12),
        ("Server类型", lambda row: str(row.get("gtm_server_type") or ""), 12),
        ("GTM VS", lambda row: str(row.get("gtm_vs_name") or ""), 16),
        ("GTM VIP", lambda row: str(row.get("gtm_target") or ""), 18),
        ("GTM VS监控", lambda row: str(row.get("gtm_vs_monitor") or ""), 12),
        ("GTM VS启用", lambda row: _fmt_bool(row.get("gtm_vs_enabled")), 10),
    ]
    for prefix, level in (("一级", "l1"), ("二级", "l2"), ("三级", "l3")):
        for key, label, width in _LEVEL_EXPORT_FIELDS:
            columns.append((f"{prefix}·{label}", _level_export_extractor(level, key), width))
        columns.append((f"{prefix}·级联", _level_export_extractor(level, "matched"), 8))
    columns.extend(
        [
            ("终点地址#端口", lambda row: str(row.get("final_target") or ""), 20),
            ("终点类型", lambda row: _fmt_final_type(row.get("final_type")), 12),
            ("负责人", lambda row: str(row.get("owner") or ""), 12),
            ("负责人状态", lambda row: _fmt_owner_status(row.get("owner_status")), 10),
            ("负责人主机名", lambda row: str(row.get("owner_hostname") or ""), 16),
            ("匹配IP", lambda row: str(row.get("final_ip") or ""), 16),
            ("链路级数", lambda row: _fmt_int(row.get("depth")), 8),
            ("说明", lambda row: str(row.get("note") or ""), 24),
        ]
    )
    return columns


SOFT_EXPORT_COLUMNS = _build_soft_export_columns()
SOFT_EXPORT_HEADERS = [header for header, _, _ in SOFT_EXPORT_COLUMNS]
SOFT_EXPORT_COLUMN_WIDTHS = tuple(width for _, _, width in SOFT_EXPORT_COLUMNS)


@api_view(["GET"])
def internet_analysis_soft_export(request):
    """导出软资产全字段大表: GET /api/analysis/internet-analysis-soft/export/?search=&device=&inconsistent=

    过滤参数与列表接口一致（``_filter_domains``）；列序与前端展示列一致，
    负责人 / 终点类型 / 级联标记在导出里落成文案。
    """
    domains = _filter_domains(request.query_params)

    index = _AssetIndex()
    owner_records = _load_owner_records()

    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:
        sheet = workbook.create_sheet()
    sheet.title = "域名资产关联关系"
    sheet.append(SOFT_EXPORT_HEADERS)
    for domain in domains:
        result = analyze_domain(domain, index)
        for row in build_soft_rows(result, owner_records):
            sheet.append([extract(row) for _, extract, _ in SOFT_EXPORT_COLUMNS])
    for column, width in enumerate(SOFT_EXPORT_COLUMN_WIDTHS, start=1):
        cast(Worksheet, sheet).column_dimensions[get_column_letter(column)].width = width

    buffer = BytesIO()
    workbook.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    filename = f"domain-asset-relations-{date.today():%Y%m%d}.xlsx"
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response
