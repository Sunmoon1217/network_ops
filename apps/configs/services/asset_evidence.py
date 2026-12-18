"""软资产证据链（T4 详情展开）：按资产归一键反查配置行，产出全部参数。

域名资产（FQDN）→ ``GtmWideip`` → ``GtmPool``（含成员）→ ``GtmVServer`` /
``GtmServer``；负载均衡服务资产（``VIP#port``）→ ``LtmVirtualServer`` →
``LtmPool`` / ``LtmPoolMember``，云 SLB 资产附监听段（实例 / 监听 / 服务器组 /
后端）。配置行只读、零写操作，与归并链路（``services/softasset``）共用同一套
归一键口径；接口封装在 ``configs/api/views.py``，前端资产页展开时懒加载。
"""

from configs.models import (
    AliyunLbBackendServer,
    AliyunLbListener,
    AliyunLbServerGroup,
    GtmPool,
    GtmWideip,
    LtmPool,
    LtmPoolMember,
    LtmVirtualServer,
)
from configs.services.softasset.build import (
    DOMAIN_SCOPE_INTERNAL,
    domain_scope_for_device,
    lb_asset_key,
    normalize_fqdn,
    parse_member_entry,
    vserver_index,
)
from configs.services.softasset.scope import external_gtm_device_ids


def domain_evidence(fqdn: str, rtype: str = "", scope: str = "") -> dict:
    """一个域名资产（fqdn + 记录类型 + 内外网）的 GTM 全参数证据链，按设备分组。

    归一域名（小写、去尾点）匹配所有设备上的 ``GtmWideip``，记录类型精确匹配，
    并按来源设备是否在「外网GTM」分组过滤内外网；逐池展开 ``GtmPool`` 全部
    参数与成员，成员再挂上 ``GtmVServer`` / ``GtmServer`` 的全部参数。池 /
    虚拟服务器查不到时给 ``found`` / ``vserver: null``，链路断点在页面上可见。
    """
    key = normalize_fqdn(fqdn)
    external_ids = external_gtm_device_ids()
    target_scope = scope or DOMAIN_SCOPE_INTERNAL
    wideips = [
        wideip
        for wideip in GtmWideip.objects.select_related("device").order_by("device__hostname", "name", "rtype", "pk")
        if normalize_fqdn(wideip.name) == key and (not rtype or wideip.rtype == rtype) and domain_scope_for_device(wideip.device_id, external_ids) == target_scope
    ]
    device_ids = {wideip.device_id for wideip in wideips}
    pool_names = {name for wideip in wideips for name in wideip.pool_names}
    pools: dict[tuple[int, str], GtmPool] = {}
    if pool_names:
        pools = {(pool.device_id, pool.name): pool for pool in GtmPool.objects.filter(device_id__in=device_ids, name__in=pool_names)}
    vservers = vserver_index(device_ids)

    sources = []
    for wideip in wideips:
        pool_nodes = []
        for pool_name in wideip.pool_names:
            pool = pools.get((wideip.device_id, pool_name))
            node: dict = {
                "name": pool_name,
                "found": pool is not None,
                "lb_mode": pool.lb_mode if pool else "",
                "alternate_mode": pool.alternate_mode if pool else "",
                "fallback_mode": pool.fallback_mode if pool else "",
                "fallback_ip": pool.fallback_ip if pool and pool.fallback_ip else "",
                "ttl": pool.ttl if pool else None,
                "monitor": list(pool.monitor or []) if pool else [],
                "members": [],
            }
            for entry in (pool.members or []) if pool else []:
                server_name, vs_name = parse_member_entry(entry)
                raw = entry if isinstance(entry, dict) else {}
                # 双轨：Saver 归一后是 status / order，旧模板 / 手工 payload 给 member_status / member_order
                # target 是解析到的 GTM 虚拟服务器全参数（名字另存 vserver，避免键冲突）
                member: dict = {
                    "server": server_name,
                    "vserver": vs_name,
                    "status": str(raw.get("status") or raw.get("member_status") or ""),
                    "order": raw.get("order", raw.get("member_order")) if isinstance(raw, dict) else None,
                    "ratio": raw.get("ratio", raw.get("member_ratio")) if isinstance(raw, dict) else None,
                    "monitor": str(raw.get("monitor") or raw.get("member_monitor") or ""),
                    "target": None,
                }
                target = vservers.get((wideip.device_id, server_name, vs_name))
                if target is not None:
                    gtm_server = target.server
                    member["target"] = {
                        "name": target.name,
                        "ip_address": target.ip_address or "",
                        "port": target.port or "",
                        "monitor": target.monitor or "",
                        "enabled": target.enabled,
                        "server": {
                            "name": gtm_server.name,
                            "datacenter": gtm_server.datacenter,
                            "monitor": gtm_server.monitor,
                            "server_type": gtm_server.server_type,
                        },
                    }
                node["members"].append(member)
            pool_nodes.append(node)
        sources.append(
            {
                "device": wideip.device.hostname,
                "wideip": {
                    "name": wideip.name,
                    "rtype": wideip.rtype,
                    "lb_mode": wideip.lb_mode,
                    "pools": wideip.pool_entries(),
                },
                "pools": pool_nodes,
            }
        )
    return {"fqdn": key, "rtype": rtype, "scope": target_scope, "sources": sources}


def _ltm_pool_node(device_id: int, pool_name: str) -> dict | None:
    """一个 LTM 池的全参数 + 成员列表；池不存在返回 None。"""
    pool = LtmPool.objects.filter(device_id=device_id, name=pool_name).first()
    if pool is None:
        return None
    return {
        "name": pool.name,
        "mode": pool.mode,
        "monitors": list(pool.monitors or []),
        "members": [
            {"name": member.name, "address": member.address, "port": member.port or ""} for member in LtmPoolMember.objects.filter(device_id=device_id, pool_name=pool_name)
        ],
    }


def _ltm_source(virtual: LtmVirtualServer) -> dict:
    """一台设备上虚拟服务器的全部参数 + 关联池。"""
    return {
        "device": virtual.device.hostname,
        "virtual_server": {
            "name": virtual.name,
            "vs_address": virtual.vs_address,
            "vs_port": virtual.vs_port or "",
            "mask": virtual.mask or "",
            "protocol": virtual.protocol or "",
            "status": virtual.status or "",
            "source": virtual.source or "",
            "snat_type": virtual.snat_type or "",
            "pool": virtual.pool or "",
            "snat_pool": virtual.snat_pool or "",
            "persist": virtual.persist or "",
            "profiles": list(virtual.profiles or []),
            "rules": list(virtual.rules or []),
        },
        "pool": _ltm_pool_node(virtual.device_id, virtual.pool) if virtual.pool else None,
    }


def _cloud_sources(vip: str, port: str) -> list[dict]:
    """云 SLB 监听段：实例地址与端口都命中的监听，附服务器组与后端。"""
    if not vip:
        return []
    sources = []
    listeners = AliyunLbListener.objects.select_related("load_balancer").order_by("load_balancer_id", "port", "protocol")
    for listener in listeners:
        if (listener.load_balancer.address or "").strip() != vip:
            continue
        if (listener.port or "").strip() != port:
            continue
        group = None
        backends: list[dict] = []
        if listener.server_group_id:
            group_row = AliyunLbServerGroup.objects.filter(server_group_id=listener.server_group_id).first()
            if group_row is not None:
                group = {"name": group_row.name, "group_type": group_row.group_type}
            backends = [
                {
                    "server_id": backend.server_id,
                    "address": backend.address,
                    "port": backend.port or "",
                    "weight": backend.weight,
                    "server_type": backend.server_type,
                    "is_backup": backend.is_backup,
                }
                for backend in AliyunLbBackendServer.objects.filter(server_group__server_group_id=listener.server_group_id)
            ]
        lb = listener.load_balancer
        sources.append(
            {
                "load_balancer": {
                    "load_balancer_id": lb.load_balancer_id,
                    "load_balancer_name": lb.load_balancer_name,
                    "load_balancer_status": lb.load_balancer_status,
                    "address": lb.address,
                    "address_type": lb.address_type,
                    "network_type": lb.network_type,
                    "region_id": lb.region_id,
                    "vpc_id": lb.vpc_id,
                },
                "listener": {
                    "port": listener.port,
                    "protocol": listener.protocol,
                    "status": listener.status,
                    "backend_port": listener.backend_port,
                    "server_group_id": listener.server_group_id,
                    "server_group_name": listener.server_group_name,
                    "description": listener.description,
                },
                "server_group": group,
                "backends": backends,
            }
        )
    return sources


def lb_service_evidence(vip: str, port: str) -> dict:
    """一个 ``VIP#port`` 的 LTM 全参数证据链 + 云 SLB 监听段。

    本地设备按 ``(vs_address, vs_port)`` 与归一键同口径精确匹配（资产就是按
    这个键归并出来的）；云侧按实例服务地址 + 监听端口匹配。
    """
    address = (vip or "").strip()
    service_port = (port or "").strip()
    key = lb_asset_key(address, service_port)
    virtuals = (
        LtmVirtualServer.objects.select_related("device").filter(vs_address=address).order_by("device__hostname", "name", "pk") if address else LtmVirtualServer.objects.none()
    )
    sources = [_ltm_source(virtual) for virtual in virtuals if (virtual.vs_port or "").strip() == service_port]
    return {
        "asset_key": key,
        "vip": address,
        "port": service_port,
        "sources": sources,
        "cloud": _cloud_sources(address, service_port),
    }
