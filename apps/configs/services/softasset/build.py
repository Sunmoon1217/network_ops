"""软资产「算」这一半：配置行 → 候选资产值（纯计算，零写操作）。

``GtmWideip`` → 域名资产，``LtmVirtualServer``（本地）与 ``AliyunLbListener``（云）→
负载均衡服务资产；配置行只读。落库在 ``assets.services.softasset``；``kind`` 用字符串
以免 import assets（设备分组表除外，内外网判定需要）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from django.conf import settings
from django.db.models import Count

from assets.models import DeviceGroupMember
from configs.models import AliyunLbBackendServer, AliyunLbListener, AliyunLbServerGroup, GtmPool, GtmServer, GtmVServer, GtmWideip, LtmPoolMember, LtmVirtualServer

#: 地址与端口的分隔符（IPv6 也用 ``#``，与前端 ``types/lb.ts`` 同约定）
TARGET_SEPARATOR = "#"

# 域名资产内外网取值（与 DomainAsset.SCOPE_* 同值；字符串重复一处为保持纯计算）
DOMAIN_SCOPE_INTERNAL = "internal"
DOMAIN_SCOPE_EXTERNAL = "external"


@dataclass(frozen=True)
class SoftAssetDraft:
    """一条待落库的资产取值。

    ``key`` 是 ``ConfigurationItem.name``（域名 ``fqdn#rtype#scope``、服务 ``VIP#port``）；
    ``identity`` 非空时是扩展表的复合归并查找键（创建时同批写入），为空时按
    ``_SPEC`` 的 ``key_field`` 单键查找；``values`` 只含其余扩展表字段。
    """

    kind: str  # "domain" | "lb_service"
    key: str
    values: dict
    identity: dict = field(default_factory=dict)


@dataclass
class BuildResult:
    """一次计算的结果：``skipped`` 是缺归一键（空域名 / 空地址）的配置行数。"""

    drafts: list[SoftAssetDraft] = field(default_factory=list)
    skipped: int = 0


def normalize_fqdn(name: str) -> str:
    """域名归一键：去空白与尾点、统一小写（DNS 大小写不敏感）。"""
    return (name or "").strip().rstrip(".").lower()


def domain_asset_key(fqdn: str, rtype: str, scope: str) -> str:
    """域名资产归一键（兼 CI 名）：``fqdn#rtype#scope``。"""
    return f"{fqdn}#{rtype}#{scope}"


def external_gtm_device_ids() -> set[int]:
    """外网 GTM 设备 id 集合：设备分组 ``settings.EXTERNAL_GTM_GROUP``（默认「外网GTM」）的成员。

    名单内 = 外网，其余 = 内网；分组未建时为空集（全部按内网）。
    """
    return set(DeviceGroupMember.objects.filter(group__name=settings.EXTERNAL_GTM_GROUP).values_list("device_id", flat=True))


def domain_scope_for_device(device_id: int, external_ids: set[int]) -> str:
    """按 WideIP 来源设备判定内外网：命中外网分组给 external，否则 internal。"""
    return DOMAIN_SCOPE_EXTERNAL if device_id in external_ids else DOMAIN_SCOPE_INTERNAL


def lb_asset_key(vip: str, port: str | None) -> str:
    """负载均衡服务归一键：``VIP#port``；端口缺失时只有地址。"""
    address = (vip or "").strip()
    service_port = (port or "").strip()
    return f"{address}{TARGET_SEPARATOR}{service_port}" if service_port else address


def _differs(values) -> bool:
    """一组取值是否不一致（与 ``analysis.api.groups.common._differs`` 同一口径）。"""
    seen = {json.dumps(value, sort_keys=True, default=str) for value in values}
    return len(seen) > 1


def _union(values) -> list:
    """按序并集去重。"""
    union: list = []
    for items in values:
        for item in items or []:
            if item and item not in union:
                union.append(item)
    return union


def _join_ip_port(ip: str | None, port: str | None) -> str:
    if not ip:
        return ""
    service_port = (port or "").strip()
    return f"{ip}{TARGET_SEPARATOR}{service_port}" if service_port else ip


def parse_member_entry(entry) -> tuple[str, str]:
    """GTM 池成员 → ``(server 名, vserver 名)``。

    兼容入库后的 ``{"server", "vserver"}``、模板产出的 ``{"server_name", "vs_name"}``
    与手工录入的 ``"server:vs"``。（``analysis.api.analysis`` 有同一逻辑，assets 不许
    import analysis，故在此保留一份最小实现。）
    """
    if isinstance(entry, dict):
        server_name = str(entry.get("server_name") or entry.get("server") or "")
        vs_name = str(entry.get("vs_name") or entry.get("vserver") or entry.get("virtual_server") or "")
        if not server_name or not vs_name:
            left, _, right = str(entry.get("name") or "").partition(":")
            server_name = server_name or left
            vs_name = vs_name or right
        return server_name, vs_name
    server_name, _, vs_name = str(entry or "").partition(":")
    return server_name, vs_name


@dataclass
class _DomainGroup:
    """同一 ``(fqdn, rtype, scope)`` 的 WideIP 跨设备聚合（scope = 内外网）。"""

    fqdn: str
    rtype: str
    scope: str
    lb_modes: list[str] = field(default_factory=list)
    ttls: list[int] = field(default_factory=list)
    pools: list[str] = field(default_factory=list)
    fallback_ips: list[str] = field(default_factory=list)
    vips: list[str] = field(default_factory=list)
    devices: list[str] = field(default_factory=list)


@dataclass
class _ServiceGroup:
    asset_key: str
    vip: str
    port: str
    protocols: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)
    pools: list[str] = field(default_factory=list)
    profiles: list[str] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)
    devices: list[str] = field(default_factory=list)
    #: 云负载均衡实例 ID（与本地 devices 分开：云实例名不是设备主机名）
    cloud_instances: list[str] = field(default_factory=list)
    #: 每个来源自己的成员数（各设备 / 各云实例各一份，取最大值，主备不重复相加）
    member_counts: list[int] = field(default_factory=list)


def vserver_index(device_ids: set[int]) -> dict[tuple[int, str, str], GtmVServer]:
    """``(device_id, server 名, vs 名) → GtmVServer``：成员只存名字，IP 在 vs 上。"""
    server_names = dict(GtmServer.objects.filter(device_id__in=device_ids).values_list("id", "name"))
    index: dict[tuple[int, str, str], GtmVServer] = {}
    for vserver in GtmVServer.objects.filter(device_id__in=device_ids).select_related("server"):
        index[(vserver.device_id, server_names.get(vserver.server_id) or vserver.server.name, vserver.name)] = vserver
    return index


def _build_domain_groups(result: BuildResult) -> dict[tuple[str, str, str], _DomainGroup]:
    wideips = list(GtmWideip.objects.select_related("device").order_by("device__hostname", "name", "rtype", "pk"))
    device_ids = {wideip.device_id for wideip in wideips}
    pool_names = {name for wideip in wideips for name in wideip.pool_names}
    pools: dict[tuple[int, str], GtmPool] = {}
    if pool_names:
        pools = {(pool.device_id, pool.name): pool for pool in GtmPool.objects.filter(device_id__in=device_ids, name__in=pool_names)}
    vservers = vserver_index(device_ids)
    external_ids = external_gtm_device_ids()

    groups: dict[tuple[str, str, str], _DomainGroup] = {}
    for wideip in wideips:
        fqdn = normalize_fqdn(wideip.name)
        if not fqdn:
            result.skipped += 1
            continue
        scope = domain_scope_for_device(wideip.device_id, external_ids)
        group = groups.setdefault((fqdn, wideip.rtype, scope), _DomainGroup(fqdn=fqdn, rtype=wideip.rtype, scope=scope))
        group.lb_modes.append(wideip.lb_mode)
        if wideip.device.hostname not in group.devices:
            group.devices.append(wideip.device.hostname)

        for pool_name in wideip.pool_names:
            group.pools.append(pool_name)
            pool = pools.get((wideip.device_id, pool_name))
            if pool is None:
                continue
            group.ttls.append(pool.ttl)
            if pool.fallback_ip:
                group.fallback_ips.append(pool.fallback_ip)
            for entry in pool.members or []:
                server_name, vs_name = parse_member_entry(entry)
                target = vservers.get((wideip.device_id, server_name, vs_name))
                if target and target.ip_address:
                    group.vips.append(_join_ip_port(target.ip_address, target.port))
    return groups


def _domain_draft(group: _DomainGroup) -> SoftAssetDraft:
    conflict_fields = []
    if _differs(group.lb_modes):
        conflict_fields.append("lb_mode")
    if _differs(group.ttls):
        conflict_fields.append("ttl")

    return SoftAssetDraft(
        kind="domain",
        key=domain_asset_key(group.fqdn, group.rtype, group.scope),
        identity={"fqdn": group.fqdn, "rtype": group.rtype, "scope": group.scope},
        values={
            "ttl": group.ttls[0] if group.ttls else None,
            "lb_mode": group.lb_modes[0] if group.lb_modes else "",
            "pools": _union([group.pools]),
            "fallback_ips": _union([group.fallback_ips]),
            "vips": _union([group.vips]),
            "devices": group.devices,
            "inconsistent": bool(conflict_fields),
            "conflict_fields": conflict_fields,
        },
    )


def build_domain_drafts() -> BuildResult:
    """``GtmWideip`` → 域名资产候选值：按 ``(fqdn, rtype, 内外网)`` 跨设备归并。"""
    result = BuildResult()
    result.drafts = [_domain_draft(group) for group in _build_domain_groups(result).values()]
    return result


def _member_counts(device_ids: set[int]) -> dict[tuple[int, str], int]:
    rows = LtmPoolMember.objects.filter(device_id__in=device_ids).values("device_id", "pool_name").annotate(total=Count("id"))
    return {(row["device_id"], row["pool_name"]): row["total"] for row in rows}


def _add_local_services(groups: dict[str, _ServiceGroup], result: BuildResult) -> None:
    """本地设备（F5 / A10 等）的 ``LtmVirtualServer`` → 服务分组。"""
    vservers = list(LtmVirtualServer.objects.select_related("device").order_by("device__hostname", "name", "pk"))
    device_ids = {vserver.device_id for vserver in vservers}
    member_counts = _member_counts(device_ids)

    # 同一台设备上一个 VIP 引多个池时成员数求和；一台设备给这个 VIP 一份成员数
    pools_by_device: dict[str, dict[int, list[str]]] = {}
    for vserver in vservers:
        vip = (vserver.vs_address or "").strip()
        if not vip:
            # 透明 / 无地址的 VS 不构成对外服务资产（跨设备也无可归并的键）
            result.skipped += 1
            continue
        port = (vserver.vs_port or "").strip()
        key = lb_asset_key(vip, port)
        group = groups.setdefault(key, _ServiceGroup(asset_key=key, vip=vip, port=port))
        group.protocols.append(vserver.protocol or "")
        group.statuses.append(vserver.status or "")
        group.profiles.extend(vserver.profiles or [])
        group.rules.extend(vserver.rules or [])
        if vserver.device.hostname not in group.devices:
            group.devices.append(vserver.device.hostname)
        if vserver.pool:
            group.pools.append(vserver.pool)
            pools_by_device.setdefault(key, {}).setdefault(vserver.device_id, []).append(vserver.pool)

    for key, per_device in pools_by_device.items():
        for device_id, pools in per_device.items():
            groups[key].member_counts.append(sum(member_counts.get((device_id, pool), 0) for pool in pools))


def _add_cloud_services(groups: dict[str, _ServiceGroup], result: BuildResult) -> None:
    """云平台 SLB 监听 → 服务分组（归一键同样起 ``VIP#port``）。

    监听自身不存地址，VIP 取所属实例的服务地址；实例地址缺失的监听没有可归并的键，
    直接跳过。成员数取监听所关联服务器组的后端数（主备组的备份也计入，与本地池成员
    数口径一致）。
    """
    listeners = list(AliyunLbListener.objects.select_related("load_balancer").order_by("load_balancer_id", "port", "protocol"))
    if not listeners:
        return

    group_names = dict(AliyunLbServerGroup.objects.values_list("server_group_id", "name"))
    backend_rows = AliyunLbBackendServer.objects.values("server_group__server_group_id").annotate(total=Count("id"))
    backend_counts = {row["server_group__server_group_id"]: row["total"] for row in backend_rows}

    for listener in listeners:
        vip = (listener.load_balancer.address or "").strip()
        if not vip:
            result.skipped += 1
            continue
        port = (listener.port or "").strip()
        key = lb_asset_key(vip, port)
        group = groups.setdefault(key, _ServiceGroup(asset_key=key, vip=vip, port=port))
        group.protocols.append(listener.protocol or "")
        group.statuses.append(listener.status or "")
        if listener.server_group_id:
            group.pools.append(group_names.get(listener.server_group_id) or listener.server_group_id)
            group.member_counts.append(backend_counts.get(listener.server_group_id, 0))
        if listener.load_balancer.load_balancer_id not in group.cloud_instances:
            group.cloud_instances.append(listener.load_balancer.load_balancer_id)


def _service_member_count(group: _ServiceGroup) -> int:
    """各来源成员数的最大值：主备是同一份配置、云实例与本地设备也可能同服务，不能相加。"""
    return max(group.member_counts, default=0)


def _service_draft(group: _ServiceGroup) -> SoftAssetDraft:
    conflict_fields = []
    if _differs([protocol for protocol in group.protocols if protocol]):
        conflict_fields.append("protocol")
    if _differs([status for status in group.statuses if status]):
        conflict_fields.append("status")

    return SoftAssetDraft(
        kind="lb_service",
        key=group.asset_key,
        values={
            "vip": group.vip,
            "port": group.port,
            "protocol": group.protocols[0] if group.protocols else "",
            "pools": _union([group.pools]),
            "member_count": _service_member_count(group),
            "profiles": _union([group.profiles]),
            "rules": _union([group.rules]),
            "devices": group.devices,
            "cloud_instances": group.cloud_instances,
            "status": group.statuses[0] if group.statuses else "",
            "inconsistent": bool(conflict_fields),
            "conflict_fields": conflict_fields,
        },
    )


def build_lb_drafts() -> BuildResult:
    """本地配置行 + 云 SLB 监听 → 负载均衡服务候选值：按 ``VIP#port`` 归并。"""
    result = BuildResult()
    groups: dict[str, _ServiceGroup] = {}
    _add_local_services(groups, result)
    _add_cloud_services(groups, result)
    result.drafts = [_service_draft(group) for group in groups.values()]
    return result
