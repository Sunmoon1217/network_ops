"""阿里云 SLB 采集：按采集类型拆分的薄函数，只调 API、归一成可 JSON 序列化的 dict，不碰数据库。

按「要不要参数」分两层，与 ``ingest.tasks.aliyun_slb`` 的拆分任务一一对应：实例 / 监听清单 /
证书 / ACL 是**账号级列表**（不传资源参数）；监听与证书 / ACL 分页拉全，实例单次调用返回全量
（不翻页）。服务器组清单与实例默认后端、后端健康状态与转发规则要 ``LoadBalancerId``（逐实例），
组后端要组 ID（逐组）、监听协议参数要实例 + 端口（逐监听）。
``account`` 是复合键 ``云/账号``（一朵云 = ``core.IntegrationConfig`` 一个实例行，云内凭证子表
每条 AK/SK 是一个资源集账号）。出站统一走 ``AliyunASAPI``，API 定义在 ``core.integrations.aliyun.client``
的 ``aliyunapi`` 名称表（不引用产品 SDK）；落库在 ``configs.services.cloud_lb``。
接口清单与分页参数见 handbook/assets.md「云平台 SLB」。
"""

from __future__ import annotations

from logging import getLogger

from core.integrations.aliyun.client import AliyunASAPI, aliyunapi

logger = getLogger(__name__)

#: 证书 / ACL 清单接口的每页条数——不能超过 API 上限（50），超限会被钳制，
#: 按「整页才算满页」的翻页判定会提前停
ACL_PAGE_SIZE = 50

#: NextToken 分页接口的单页条数（DescribeLoadBalancerListeners 取值 1~100）
MAX_RESULTS = 100

#: 协议 → 监听详情 API（四层与七层的健康检查字段不通用）
LISTENER_DETAIL_APIS = {
    "TCP": aliyunapi.slb.tcp_listener,
    "UDP": aliyunapi.slb.udp_listener,
    "HTTP": aliyunapi.slb.http_listener,
    "HTTPS": aliyunapi.slb.https_listener,
}

#: 健康状态接口认的协议集合（与监听详情一致：tcp / udp / http / https）
_HEALTH_PROTOCOLS = ("tcp", "udp", "http", "https")

#: 七层协议（只有这两种监听有转发规则）
_LAYER7_PROTOCOLS = ("http", "https")

#: 健康状态归并时的「最差优先」排序：同一后端挂在多个监听下记最差的一个
_HEALTH_RANK = {"normal": 0, "unavailable": 1, "abnormal": 2}

#: 每个协议参与归一的健康检查字段
_HTTP_HEALTH_KEYS = ("HealthCheck", "HealthCheckType", "HealthCheckUri", "HealthCheckDomain", "HealthCheckHttpCode")
_L4_HEALTH_KEYS = ("HealthCheck", "HealthCheckType", "HealthCheckConnectPort", "HealthCheckConnectTimeout", "HealthyThreshold", "UnhealthyThreshold")


def _items(payload: dict, container: str, key: str) -> list[dict]:
    """取 ``{container: {key: [...]}}`` 嵌套列表；``container`` 直接是数组的形状也兼容。"""
    raw = payload.get(container)
    if isinstance(raw, list):
        return [entry for entry in raw if isinstance(entry, dict)]
    if isinstance(raw, dict):
        inner = raw.get(key) or []
        return [entry for entry in inner if isinstance(entry, dict)]
    return []


def _page_items(api: AliyunASAPI, api_def, container: str, key: str, *, page_size: int, **extra) -> list[dict]:
    """PageNumber / PageSize 翻页的列表（证书 / ACL 清单）。"""
    items: list[dict] = []
    page = 1
    while True:
        payload = api.call(api_def, PageNumber=page, PageSize=page_size, **extra)
        batch = _items(payload, container, key)
        items.extend(batch)
        if len(batch) < page_size:
            return items
        page += 1


def _token_items(api: AliyunASAPI, api_def, container: str, key: str, *, page_size: int = MAX_RESULTS, **extra) -> list[dict]:
    """MaxResults + NextToken 翻页的列表（监听清单）。"""
    items: list[dict] = []
    token = ""
    while True:
        params = {**extra, "MaxResults": page_size}
        if token:
            params["NextToken"] = token
        payload = api.call(api_def, **params)
        items.extend(_items(payload, container, key))
        token = str(payload.get("NextToken") or "")
        if not token:
            return items


def _health_check(attribute: dict, protocol: str) -> dict:
    """两种协议的臃肿健康检查字段归一成同一形状（只留非空项）。"""
    keys = _HTTP_HEALTH_KEYS if protocol.upper() in ("HTTP", "HTTPS") else _L4_HEALTH_KEYS
    return {key: attribute[key] for key in keys if attribute.get(key) is not None}


def _backend(backend: dict) -> dict:
    """后端成员归一（组后端与实例默认后端同一形状）。"""
    return {
        "server_id": str(backend.get("ServerId") or backend.get("ServerIp") or ""),
        "address": str(backend.get("ServerIp") or ""),
        "port": str(backend.get("Port") or ""),
        "weight": backend.get("Weight"),
        "server_type": str(backend.get("Type") or "ecs"),
        "is_backup": bool(backend.get("IsBackup")),
    }


# 账号级列表（无参数，一次拉全）


def collect_instances(account: str) -> list[dict]:
    """账号下全部 SLB 实例，归一成实例行 dict（不含监听与服务器组）。

    ``aliyunapi.slb.list`` 单次调用返回全量（不翻页）。
    """
    api = AliyunASAPI(account)
    payload = api.call(aliyunapi.slb.list)
    instances = []
    for entry in _items(payload, "LoadBalancers", "LoadBalancer"):
        load_balancer_id = str(entry.get("LoadBalancerId") or "")
        if not load_balancer_id:
            continue
        instances.append(
            {
                "load_balancer_id": load_balancer_id,
                "load_balancer_name": entry.get("LoadBalancerName") or "",
                "load_balancer_status": entry.get("LoadBalancerStatus") or "",
                "business_status": entry.get("BusinessStatus") or "",
                "spec_type": entry.get("LoadBalancerSpec") or "",
                "address_type": entry.get("AddressType") or "",
                "region_id": entry.get("RegionId") or api.region,
                "vpc_id": entry.get("VpcId") or "",
                "vswitch_id": entry.get("VSwitchId") or "",
                "network_type": entry.get("NetworkType") or "",
                "address": entry.get("Address") or "",
                "address_ip_version": entry.get("AddressIPVersion") or "",
                "internet_charge_type": entry.get("InternetChargeType") or "",
                "bandwidth": entry.get("Bandwidth"),
                "resource_group_id": entry.get("ResourceGroupId") or "",
                "createtime": entry.get("CreateTime") or "",
            }
        )
    return instances


def collect_listeners(account: str) -> list[dict]:
    """账号下全部监听，归一监听身份行（响应里每条自带 ``LoadBalancerId``）。

    ``aliyunapi.slb.listeners``（``LoadBalancerId`` 可不填 = 全实例，NextToken 翻页一次拉全）。

    列表应答顺带 VServerGroupId / BackendServerPort 等字段，先带上落库；协议参数（健康检查 /
    会话保持 / TLS / ACL）以监听详情接口为准，由 ``collect_listener_detail`` 逐个补齐。
    """
    api = AliyunASAPI(account)
    listeners = []
    for entry in _token_items(api, aliyunapi.slb.listeners, "Listeners", "Listener"):
        port = str(entry.get("ListenerPort") or "")
        load_balancer_id = str(entry.get("LoadBalancerId") or "")
        if not port or not load_balancer_id:
            continue
        listeners.append(
            {
                "load_balancer_id": load_balancer_id,
                "port": port,
                "protocol": str(entry.get("ListenerProtocol") or "").upper(),
                "status": str(entry.get("Status") or ""),
                "backend_port": str(entry.get("BackendServerPort") or ""),
                "server_group_id": str(entry.get("VServerGroupId") or entry.get("MasterSlaveServerGroupId") or ""),
                "description": str(entry.get("Description") or ""),
            }
        )
    return listeners


def collect_certificates(account: str) -> list[dict]:
    """服务器证书清单：``aliyunapi.slb.server_certificates`` 翻页 → ``AliyunProfile`` 形状。"""
    api = AliyunASAPI(account)
    profiles = []
    for cert in _page_items(api, aliyunapi.slb.server_certificates, "ServerCertificates", "ServerCertificate", page_size=ACL_PAGE_SIZE):
        cert_id = str(cert.get("ServerCertificateId") or "")
        if not cert_id:
            continue
        profiles.append(
            {
                "profile_id": cert_id,
                "name": str(cert.get("ServerCertificateName") or ""),
                "profile_type": "server_certificate",
                "region": api.region,
                "payload": {
                    "fingerprint": cert.get("Fingerprint") or "",
                    "common_name": cert.get("CommonName") or "",
                    "domain": cert.get("Domain") or "",
                    "expire_time": cert.get("ExpireTime") or "",
                },
                "description": str(cert.get("ServerCertificateName") or ""),
            }
        )
    return profiles


def collect_acls(account: str) -> list[dict]:
    """访问控制列表清单：``aliyunapi.slb.acls`` 翻页 → ``AliyunProfile`` 形状。"""
    api = AliyunASAPI(account)
    profiles = []
    for acl in _page_items(api, aliyunapi.slb.acls, "Acls", "Acl", page_size=ACL_PAGE_SIZE):
        acl_id = str(acl.get("AclId") or "")
        if not acl_id:
            continue
        profiles.append(
            {
                "profile_id": acl_id,
                "name": str(acl.get("AclName") or ""),
                "profile_type": "acl",
                "region": api.region,
                "payload": {
                    "address_ip_version": acl.get("AddressIPVersion") or "",
                    "entries": acl.get("AclEntries") or [],
                },
                "description": str(acl.get("AclName") or ""),
            }
        )
    return profiles


# 实例级清单（需要 LoadBalancerId）


def collect_server_groups(account: str, load_balancer_id: str) -> list[dict]:
    """实例的服务器组清单：只归一身份（组 ID / 名称 / 类型）。

    由 ``aliyunapi.slb.vserver_groups`` 与 ``aliyunapi.slb.master_slave_server_groups`` 两个列表接口合并。

    后端成员要按组 ID 逐组查属性接口，由 ``collect_group_backends`` 采集（任务链里是独立的
    逐组任务）。
    """
    api = AliyunASAPI(account)
    groups: list[dict] = []

    payload = api.call(aliyunapi.slb.vserver_groups, LoadBalancerId=load_balancer_id)
    for group in _items(payload, "VServerGroups", "VServerGroup"):
        group_id = str(group.get("ServerGroupId") or "")
        if not group_id:
            continue
        groups.append(
            {
                "server_group_id": group_id,
                "name": str(group.get("VServerGroupName") or ""),
                "group_type": "vserver",
            }
        )

    payload = api.call(aliyunapi.slb.master_slave_server_groups, LoadBalancerId=load_balancer_id)
    for group in _items(payload, "MasterSlaveServerGroups", "MasterSlaveServerGroup"):
        group_id = str(group.get("MasterSlaveServerGroupId") or "")
        if not group_id:
            continue
        groups.append(
            {
                "server_group_id": group_id,
                "name": str(group.get("MasterSlaveServerGroupName") or ""),
                "group_type": "master_slave",
            }
        )
    return groups


def collect_instance_backends(account: str, load_balancer_id: str) -> list[dict]:
    """实例的默认后端服务器组：没挂服务器组的监听直接把流量打到这组成员上。

    数据源是 ``aliyunapi.slb.info``（``DescribeLoadBalancerAttribute``）的 ``BackendServers``。
    """
    payload = AliyunASAPI(account).call(aliyunapi.slb.info, LoadBalancerId=load_balancer_id)
    return [_backend(backend) for backend in _items(payload, "BackendServers", "BackendServer") if backend.get("ServerId") or backend.get("ServerIp")]


# 逐个详情（需要组 ID / 实例 + 端口）


def collect_group_backends(account: str, group_type: str, group_id: str) -> list[dict]:
    """单服务器组的后端成员：失败上抛由任务侧补失败记录。

    普通组查 ``aliyunapi.slb.vserver_group_attribute``，主备组查 ``aliyunapi.slb.master_slave_server_group_attribute``。
    """
    api = AliyunASAPI(account)
    if group_type == "master_slave":
        payload = api.call(aliyunapi.slb.master_slave_server_group_attribute, MasterSlaveServerGroupId=group_id)
        backend_key = "MasterSlaveBackendServers"
    else:
        payload = api.call(aliyunapi.slb.vserver_group_attribute, VServerGroupId=group_id)
        backend_key = "BackendServers"
    return [_backend(backend) for backend in _items(payload, backend_key, backend_key.removesuffix("s"))]


def collect_listener_detail(account: str, load_balancer_id: str, port: str, protocol: str) -> dict:
    """单监听详情：按协议查属性接口，归一「监听行更新字段 + AliyunProtocol 协议参数」。

    未知协议或采集失败返回空 dict——监听身份行已在清单阶段落库，详情下轮再补。
    """
    proto = protocol.upper()
    api_def = LISTENER_DETAIL_APIS.get(proto)
    if api_def is None:
        return {}
    try:
        attribute = AliyunASAPI(account).call(api_def, LoadBalancerId=load_balancer_id, ListenerPort=int(port))
    except Exception as exc:
        logger.warning("SLB 监听详情采集失败 %s %s:%s - %s", load_balancer_id, protocol, port, exc)
        return {}
    return {
        # 监听行更新字段
        "status": str(attribute.get("Status") or ""),
        "backend_port": str(attribute.get("BackendServerPort") or ""),
        "server_group_id": str(attribute.get("VServerGroupId") or attribute.get("MasterSlaveServerGroupId") or ""),
        # AliyunProtocol 协议参数
        "scheduler": attribute.get("Scheduler") or "",
        "health_check": _health_check(attribute, proto),
        "sticky_session": attribute.get("StickySession") or "",
        "sticky_session_type": attribute.get("StickySessionType") or "",
        "cookie": attribute.get("Cookie") or "",
        "cookie_timeout": attribute.get("CookieTimeout"),
        "idle_timeout": attribute.get("IdleTimeout"),
        "request_timeout": attribute.get("RequestTimeout"),
        "established_timeout": attribute.get("EstablishedTimeout"),
        "gzip": attribute.get("Gzip") or "",
        "x_forwarded_for": attribute.get("XForwardedFor") or "",
        "enable_http2": attribute.get("EnableHttp2") or "",
        "tls_cipher_policy_id": attribute.get("TLSCipherPolicy") or "",
        "certificate_id": str(attribute.get("ServerCertificateId") or ""),
        "ca_certificate_id": str(attribute.get("CACertificateId") or ""),
        "acl_id": str(attribute.get("AclId") or ""),
        "acl_type": attribute.get("AclType") or "",
        "acl_status": attribute.get("AclStatus") or "",
    }


# 实例级运行态：后端健康状态与七层转发规则（逐实例任务，要 LoadBalancerId）


def _collect_health_status(account: str, load_balancer_id: str, listeners: list[dict]) -> dict[str, str]:
    """按监听探后端健康状态，归一成 ``后端标识:后端端口 -> 状态``。

    这是运行态不是配置：``DescribeHealthStatus`` 只能按监听查，所以逐监听一次调用。单监听
    失败只 warning（该监听的后端状态留空），不影响其余监听与实例本身。同一后端挂在多个
    监听下时按 ``_HEALTH_RANK`` 记最差的一个。
    """
    health: dict[str, str] = {}
    api = AliyunASAPI(account)
    for listener in listeners:
        port = str(listener.get("port") or "")
        protocol = str(listener.get("protocol") or "").lower()
        if not port or protocol not in _HEALTH_PROTOCOLS:
            continue
        try:
            payload = api.call(aliyunapi.slb.health_status, LoadBalancerId=load_balancer_id, ListenerPort=int(port), ListenerProtocol=protocol)
        except Exception as exc:
            logger.warning("SLB 后端健康状态采集失败 %s %s:%s - %s", load_balancer_id, protocol, port, exc)
            continue
        for backend in _items(payload, "BackendServers", "BackendServer"):
            server_id = str(backend.get("ServerId") or backend.get("ServerIp") or "")
            status = str(backend.get("ServerHealthStatus") or "")
            if not server_id or not status:
                continue
            key = f"{server_id}:{backend.get('Port') or ''}"
            if _HEALTH_RANK.get(status, 0) >= _HEALTH_RANK.get(health.get(key, ""), -1):
                health[key] = status
    return health


def _collect_rules(account: str, load_balancer_id: str, listeners: list[dict]) -> list[dict]:
    """按监听采转发规则：只有七层监听有，域名 / 路径是转发条件、目标是虚拟服务器组。

    ``DescribeRules`` 同样只能按监听查，所以逐监听一次调用；单监听失败只 warning，不影响
    其余监听与实例本身。域名 / 路径的云侧键名以现场探活为准，不符时改这里。
    """
    rules: list[dict] = []
    seen: set[str] = set()
    api = AliyunASAPI(account)
    for listener in listeners:
        port = str(listener.get("port") or "")
        protocol = str(listener.get("protocol") or "").lower()
        if not port or protocol not in _LAYER7_PROTOCOLS:
            continue
        try:
            payload = api.call(aliyunapi.slb.rules, LoadBalancerId=load_balancer_id, ListenerPort=int(port), ListenerProtocol=protocol)
        except Exception as exc:
            logger.warning("SLB 转发规则采集失败 %s %s:%s - %s", load_balancer_id, protocol, port, exc)
            continue
        for rule in _items(payload, "Rules", "Rule"):
            rule_id = str(rule.get("RuleId") or "")
            if not rule_id or rule_id in seen:
                continue
            seen.add(rule_id)
            rules.append(
                {
                    "rule_id": rule_id,
                    "rule_name": str(rule.get("RuleName") or ""),
                    "listener_port": port,
                    "listener_protocol": protocol,
                    "domain": str(rule.get("Domain") or ""),
                    "url": str(rule.get("Url") or ""),
                    "server_group_id": str(rule.get("VServerGroupId") or ""),
                }
            )
    return rules


def collect_instance_health_rules(account: str, load_balancer_id: str, listeners: list[dict]) -> dict:
    """单实例的运行态：后端健康状态与七层转发规则（监听清单由调用方从库读传入）。

    Returns:
        ``{"backend_health": {后端:端口 -> 状态}, "rules": [规则 dict]}``，落库在
        ``configs.services.cloud_lb.apply_aliyun_instance_health_rules``。
    """
    return {"backend_health": _collect_health_status(account, load_balancer_id, listeners), "rules": _collect_rules(account, load_balancer_id, listeners)}
