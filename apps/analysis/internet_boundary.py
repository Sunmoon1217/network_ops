"""边界驱动大表（INT-BR / INT-LLB 可达链路）：从边界 VIP 出发 → 反查域名 → 展开 LTM 链路。

与 ``internet_soft``（域名驱动、自上而下）相反，本页以 ``Device.hostname`` 命中
``BR`` / ``LLB`` 关键字的边界设备为基准，取其**非全零 VIP**（排除 ``0.0.0.0`` / ``::``）
作为「边界可达 VIP」集；再按归一地址反查引用它的域名（GTM 池成员 → GTM 虚拟服务器
``ip_address``，即 DNS 记录值），最后沿 GTM 池 → GTM 虚拟服务器 → LTM VS → 池 →
内网成员展开成一行一条链路的大表。

一个 VIP 命中多个域名、一个域名解析成多个 VIP 都靠**全量笛卡尔展开**表达（多行），
去重交给人工——因此这里不做算法折叠，也不建快照表（现算 + 内存分页）。

链路解析复用 ``analysis.internet_soft`` 的 ``_AssetIndex`` / ``analyze_domain`` /
``build_soft_rows`` 等：先建 VIP→域名反查索引，逐个域名走软资产同款解析，再给命中
该边界 VIP 的行补上 VIP 段列。列口径见 handbook/analysis.md。
"""

from analysis.internet_soft import (
    _AssetIndex,
    _normalize_ip,
    _parse_member_entry,
    analyze_domain,
    build_soft_rows,
)
from assets.models import DomainAsset
from configs.models import GtmPool, GtmWideip, LtmVirtualServer
from core import config

# 边界 VIP 地址的「全零」哨兵：IPv4 / IPv6 的默认（全零）地址都不携带具体可达信息，必须排除
BOUNDARY_ZERO_ADDRESSES = frozenset({"0.0.0.0", "::"})


class _BoundaryIndex(_AssetIndex):
    """边界分析索引：在软资产索引基础上加两张反查表。

    - ``vip_to_fqdns``：归一地址 → 引用它的归一 FQDN 集合。来源是
      ``GtmWideip → GtmPool → members → GtmVServer.ip_address``（即 DNS 记录值），
      用于「VIP → 域名」反查，覆盖一个 VIP 命中多个域名的情况。
    - ``boundary_device_ids``：``Device.hostname`` 命中边界关键字（默认 BR / LLB）的
      设备 id 集合，边界 VIP 只从这些设备上的 LTM 虚拟服务器取。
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
    """边界设备关键字：运行级配置 ``NETOPS_BOUNDARY_HOST_KEYWORDS``（逗号 / 顿号分隔），默认 BR / LLB。"""
    raw = config.get_str("NETOPS_BOUNDARY_HOST_KEYWORDS")
    parts = raw.replace("，", ",").replace("、", ",").split(",")
    return tuple(part.strip() for part in parts if part.strip())


def _boundary_device_ids() -> set[int]:
    """``Device.hostname`` 命中任一关键字的边界设备 id 集合。"""
    from assets.models import Device

    ids: set[int] = set()
    for keyword in _boundary_keywords():
        ids |= set(Device.objects.filter(hostname__icontains=keyword).values_list("id", flat=True))
    return ids


def _is_boundary_vip(virtual: LtmVirtualServer, index: _BoundaryIndex) -> bool:
    """边界 VIP 判定：设备是边界设备、地址非全零、且是 DNS 记录值（被某域名引用）。"""
    if virtual.device_id not in index.boundary_device_ids:
        return False
    normalized = _normalize_ip(virtual.vs_address)
    if not normalized or normalized in BOUNDARY_ZERO_ADDRESSES:
        return False
    return bool(index.vip_to_fqdns.get(normalized))


def _boundary_vip_candidates(index: _BoundaryIndex) -> list[LtmVirtualServer]:
    """边界 VIP 候选：边界设备上的 LTM 虚拟服务器，按 VIP 地址、端口排序（去重前）。"""
    return [
        virtual
        for virtual in LtmVirtualServer.objects.filter(device_id__in=index.boundary_device_ids).select_related("device").order_by("vs_address", "vs_port", "pk")
        if _is_boundary_vip(virtual, index)
    ]


def _scope_for_wideips(wideips: list[GtmWideip], index: _BoundaryIndex) -> str:
    """VIP 命中域名的内外网：任一来源设备属外网 GTM 分组即外网，否则内网。"""
    for wideip in wideips:
        if wideip.device_id in index.external_gtm_device_ids:
            return DomainAsset.SCOPE_EXTERNAL
    return DomainAsset.SCOPE_INTERNAL


def _build_domain_result(index: _BoundaryIndex, link_index: _AssetIndex, fqdn: str, rtype: str, scope: str, wideips: list[GtmWideip]) -> dict:
    """为「VIP 反查出的域名」现场拼出与软资产 ``analyze_domain`` 同构的结果（不建 DomainAsset）。

    边界链路的域名来自 VIP 反查（GTM 记录值），未必已归并成 ``DomainAsset``；这里直接
    按归一 FQDN 取 wideip、构造一个轻量 domain 对象交给 ``analyze_domain``，让链路解析
    与软资产大表完全同构。``link_index`` 是剔除边界设备后的链路索引（防 VIP 自环）。
    ``rtype`` 取首个 wideip 的记录类型，``scope`` 由来源设备判定。
    """
    domain = DomainAsset(fqdn=fqdn, rtype=rtype, scope=scope)
    domain.pk = None  # type: ignore[assignment]  # 内存对象，无落库主键
    domain.devices = sorted({str(wideip.device.hostname) for wideip in wideips})
    return analyze_domain(domain, link_index)


def _link_index(base: _BoundaryIndex) -> _AssetIndex:
    """构造剔除边界设备后的链路索引（复用 base 已建好的其余索引）。

    边界设备自身也可能有 VS 地址等于该 VIP（如 BR 上的透明发布条目），按地址退化
    匹配会先命中自己（pk 更小）、链路终止在边界设备；边界大表要的是 VIP → 域名 →
    **下游 LTM** → 内网终点，因此链路解析用的 LTM VS 索引只保留非边界设备。
    """
    link = _AssetIndex()
    link.__dict__.update(base.__dict__)
    link.ltm_virtuals = {key: [v for v in vs if v.device_id not in base.boundary_device_ids] for key, vs in base.ltm_virtuals.items()}
    link.ltm_virtuals = {k: v for k, v in link.ltm_virtuals.items() if v}
    link.ltm_virtuals_by_addr = {key: [v for v in vs if v.device_id not in base.boundary_device_ids] for key, vs in base.ltm_virtuals_by_addr.items()}
    link.ltm_virtuals_by_addr = {k: v for k, v in link.ltm_virtuals_by_addr.items() if v}
    return link


def build_boundary_rows(params: dict | None = None) -> list[dict]:
    """边界驱动大表现算：每个边界 VIP × 每个命中域名，全量展开成「一行一条链路」。

    行 = 软资产大表行（GTM / LTM / 终点 / 负责人列完全同款）再加 VIP 段列：
    ``boundary_devices``（该 VIP 归属的边界设备主机名）、``vip`` / ``vip_target``
    （VIP 地址、``地址#端口``）、``vip_fqdn_count``（该 VIP 命中的域名数，用于识别
    「一个公网 IP 对应多个域名」）。同一 VIP 命中多个域名会各出一行，多对多靠多行
    表达、去重交给人工。过滤参数 ``search`` / ``scope`` / ``boundary_device`` 作用于 VIP 段。
    """
    params = _normalize_params(params or {})
    index = _BoundaryIndex()
    link_index = _link_index(index)

    # 按归一 VIP 分组边界设备上的候选虚拟服务器，一个地址一行 VIP 段（多端口同归该地址）
    vips: dict[str, dict] = {}
    for virtual in _boundary_vip_candidates(index):
        normalized = _normalize_ip(virtual.vs_address)
        group = vips.setdefault(
            normalized,
            {
                "vip": normalized,
                "targets": [],
                "devices": set(),
            },
        )
        target = f"{virtual.vs_address}#{virtual.vs_port}" if virtual.vs_port else str(virtual.vs_address)
        if target not in group["targets"]:
            group["targets"].append(target)
        group["devices"].add(virtual.device.hostname)  # pyrefly: ignore[missing-attribute]  # select_related 后 ForeignKey 解析为 Device

    rows: list[dict] = []
    for normalized, group in vips.items():
        fqdns = index.vip_to_fqdns.get(normalized, set())
        vip_target = " / ".join(group["targets"])
        vip_devices = "、".join(sorted(group["devices"]))
        for fqdn in sorted(fqdns):
            wideips = index.wideips_by_fqdn.get(fqdn, [])
            if not wideips:
                continue
            # 域名展示名取 wideip 名（内存 domain 无 ci 关联，软资产行的 fqdn 靠 ci.name 会是空）
            display_fqdn = str(wideips[0].name or "").strip().rstrip(".").lower() or fqdn
            rtype = str(wideips[0].rtype or "")
            scope = _scope_for_wideips(wideips, index)
            result = _build_domain_result(index, link_index, fqdn, rtype, scope, wideips)
            # 精简口径：只保留边界 VIP / 域名 / VIP 对应的内网终点，其余软资产大表列先去掉
            for soft_row in build_soft_rows(result):
                # 脏池成员（0.0.0.0 / :: 不携带可达信息）不产生链路行
                if soft_row.get("final_ip") in BOUNDARY_ZERO_ADDRESSES:
                    continue
                rows.append(
                    {
                        "vip": group["vip"],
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
    """VIP 段过滤：``scope``（内外网）/ ``boundary_device``（边界设备主机名）/ ``search``（域名 / VIP）。"""
    params = _normalize_params(params)
    scope = params.get("scope")
    if scope in (DomainAsset.SCOPE_INTERNAL, DomainAsset.SCOPE_EXTERNAL):
        rows = [row for row in rows if row["asset_scope"] == scope]

    device = params.get("boundary_device")
    if device:
        rows = [row for row in rows if device.lower() in row["boundary_devices"].lower()]

    term = params.get("search").lower()
    if term:
        rows = [row for row in rows if term in row["fqdn"].lower() or term in row["vip"].lower() or term in row["vip_target"].lower()]

    return rows
