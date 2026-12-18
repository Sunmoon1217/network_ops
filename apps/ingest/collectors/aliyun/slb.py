"""阿里云 SLB 采集：只调 API、归一成可 JSON 序列化的 dict，不碰数据库。

调用的 API 只引用 core 的名称表（``aliyunapi.slb.*``），本模块不 import 产品 SDK；
出站通道与名称表见 handbook/integrations.md「阿里云通道」。
落库在 ``configs.services.cloud_lb.apply_aliyun_slb``（写入权归 configs）。
调用的接口与归一形状（listeners / server_groups 的字段来源）见 handbook/assets.md「云平台 SLB」。
"""

from __future__ import annotations

from logging import getLogger

from core.integrations.aliyun import ApiSpec, aliyunapi, slb_call

logger = getLogger(__name__)

#: 每页条数（DescribeLoadBalancers 走 PageNumber / PageSize 分页）
PAGE_SIZE = 100

#: 协议 → 属性查询 API；四层与七层的健康检查字段不通用
_LISTENER_APIS: dict[str, ApiSpec] = {
    "tcp": aliyunapi.slb.tcp_listener,
    "udp": aliyunapi.slb.udp_listener,
    "http": aliyunapi.slb.http_listener,
    "https": aliyunapi.slb.https_listener,
}

#: 每个协议参与归一的健康检查字段
_HTTP_HEALTH_KEYS = ("HealthCheck", "HealthCheckType", "HealthCheckUri", "HealthCheckDomain", "HealthCheckHttpCode")
_L4_HEALTH_KEYS = ("HealthCheck", "HealthCheckType", "HealthCheckConnectPort", "HealthCheckConnectTimeout", "HealthyThreshold", "UnhealthyThreshold")

#: 只有七层监听有转发规则（按域名 / 路径分流），四层没有
_LAYER7_PROTOCOLS = ("http", "https")


#: ``DescribeHealthStatus`` 的 ServerHealthStatus 取值排序；后端挂在多个监听下时取最差的那个
_HEALTH_RANK = {"normal": 0, "unavailable": 1, "abnormal": 2}


def _pages(account: str) -> list[dict]:
    """按 PageNumber 翻页取全部 SLB 实例。"""
    items: list[dict] = []
    page = 1
    while True:
        payload = slb_call(account, aliyunapi.slb.list, PageNumber=page, PageSize=PAGE_SIZE)
        batch = (payload.get("LoadBalancers") or {}).get("LoadBalancer") or []
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            return items
        page += 1


def _health_check(attribute: dict, protocol: str) -> dict:
    """两种协议的臃肿健康检查字段归一成同一形状（只留非空项）。"""
    keys = _HTTP_HEALTH_KEYS if protocol.lower() in ("http", "https") else _L4_HEALTH_KEYS
    return {key: attribute[key] for key in keys if attribute.get(key) is not None}


def _listener_attribute(account: str, load_balancer_id: str, protocol: str, port: str) -> dict:
    """单个监听的属性；未知协议或单次失败返回空 dict（不拖垮整个实例）。"""
    api = _LISTENER_APIS.get(protocol.lower())
    if api is None:
        return {}
    try:
        return slb_call(account, api, LoadBalancerId=load_balancer_id, ListenerPort=int(port))
    except Exception as exc:
        logger.warning("SLB 监听属性采集失败 %s %s:%s - %s", load_balancer_id, protocol, port, exc)
        return {}


def _collect_listeners(account: str, load_balancer_id: str) -> list[dict]:
    """实例的全部监听：状态 / 调度 / 健康检查 / 证书 / 关联服务器组都来自属性接口。"""
    payload = slb_call(account, aliyunapi.slb.listeners, LoadBalancerId=load_balancer_id, MaxResults=500)
    entries = (payload.get("Listeners") or {}).get("Listener") or []

    listeners = []
    for entry in entries:
        port = str(entry.get("ListenerPort") or "")
        if not port:
            continue
        protocol = str(entry.get("ListenerProtocol") or "").upper()
        attribute = _listener_attribute(account, load_balancer_id, protocol, port)
        listeners.append(
            {
                # 身份与关联（落 AliyunLbListener）
                "port": port,
                "protocol": protocol,
                "status": attribute.get("Status") or entry.get("Status") or "",
                "backend_port": str(attribute.get("BackendServerPort") or entry.get("BackendServerPort") or ""),
                "server_group_id": str(attribute.get("VServerGroupId") or ""),
                "description": str(entry.get("Description") or ""),
                # 协议参数（落 AliyunProtocol）
                "scheduler": attribute.get("Scheduler") or "",
                "health_check": _health_check(attribute, protocol),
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
        )
    return listeners


def _collect_health_status(account: str, load_balancer_id: str, listeners: list[dict]) -> dict[str, str]:
    """按监听探后端健康状态，归一成 ``后端标识:后端端口 -> 状态``。

    这是运行态不是配置：``DescribeHealthStatus`` 只能按监听查，所以逐监听一次调用。单监听
    失败只 warning（该监听的后端状态留空），不影响其余监听与实例本身。
    """
    health: dict[str, str] = {}
    for listener in listeners:
        port = str(listener.get("port") or "")
        protocol = str(listener.get("protocol") or "").lower()
        if not port or protocol not in _LISTENER_APIS:
            continue
        try:
            payload = slb_call(account, aliyunapi.slb.health_status, LoadBalancerId=load_balancer_id, ListenerPort=int(port), ListenerProtocol=protocol)
        except Exception as exc:
            logger.warning("SLB 后端健康状态采集失败 %s %s:%s - %s", load_balancer_id, protocol, port, exc)
            continue
        for backend in (payload.get("BackendServers") or {}).get("BackendServer") or []:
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
    for listener in listeners:
        port = str(listener.get("port") or "")
        protocol = str(listener.get("protocol") or "").lower()
        if not port or protocol not in _LAYER7_PROTOCOLS:
            continue
        try:
            payload = slb_call(account, aliyunapi.slb.rules, LoadBalancerId=load_balancer_id, ListenerPort=int(port), ListenerProtocol=protocol)
        except Exception as exc:
            logger.warning("SLB 转发规则采集失败 %s %s:%s - %s", load_balancer_id, protocol, port, exc)
            continue
        for rule in (payload.get("Rules") or {}).get("Rule") or []:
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


def _collect_profiles(account: str) -> list[dict]:
    """实例级修饰对象：访问控制列表 / 服务器证书。

    两者在阿里云是两个独立接口，形状差异大，统一成 profile_id + profile_type + payload；
    单个接口失败只 warning，不影响其余一类与监听本身。

    TLS 加密策略（``ListTLSCipherPolicies``）已移出采集：现场环境该动作不可用。监听上绑定的
    策略 ID 不受影响，它来自监听属性接口的 ``TLSCipherPolicy``。
    """
    profiles: list[dict] = []

    try:
        payload = slb_call(account, aliyunapi.slb.acls, PageSize=100)
        for acl in (payload.get("Acls") or {}).get("Acl") or []:
            acl_id = str(acl.get("AclId") or "")
            if not acl_id:
                continue
            profiles.append(
                {
                    "profile_id": acl_id,
                    "name": str(acl.get("AclName") or ""),
                    "profile_type": "acl",
                    "payload": {
                        "address_ip_version": acl.get("AddressIPVersion") or "",
                        "entries": acl.get("AclEntries") or [],
                    },
                    "description": str(acl.get("AclName") or ""),
                }
            )
    except Exception as exc:
        logger.warning("SLB 访问控制列表采集失败 - %s", exc)

    try:
        payload = slb_call(account, aliyunapi.slb.server_certificates, PageSize=100)
        for cert in (payload.get("ServerCertificates") or {}).get("ServerCertificate") or []:
            cert_id = str(cert.get("ServerCertificateId") or "")
            if not cert_id:
                continue
            profiles.append(
                {
                    "profile_id": cert_id,
                    "name": str(cert.get("ServerCertificateName") or ""),
                    "profile_type": "server_certificate",
                    "payload": {
                        "fingerprint": cert.get("Fingerprint") or "",
                        "common_name": cert.get("CommonName") or "",
                        "domain": cert.get("Domain") or "",
                        "expire_time": cert.get("ExpireTime") or "",
                    },
                    "description": str(cert.get("ServerCertificateName") or ""),
                }
            )
    except Exception as exc:
        logger.warning("SLB 服务器证书采集失败 - %s", exc)

    return profiles


def _server_group_backends(account: str, group: dict) -> list[dict]:
    """主备组的后端直接内嵌在组记录里；普通组要单独查属性接口。"""
    if group.get("MasterSlaveServerGroupId"):
        return [
            {
                "server_id": str(backend.get("ServerId") or backend.get("ServerIp") or ""),
                "address": str(backend.get("ServerIp") or ""),
                "port": str(backend.get("Port") or ""),
                "weight": backend.get("Weight"),
                "server_type": "ecs",
                "is_backup": bool(backend.get("IsBackup")),
            }
            for backend in (group.get("MasterSlaveBackendServers") or {}).get("MasterSlaveBackendServer") or []
        ]

    group_id = str(group.get("ServerGroupId") or "")
    if not group_id:
        return []
    try:
        payload = slb_call(account, aliyunapi.slb.vserver_group_attribute, VServerGroupId=group_id)
    except Exception as exc:
        logger.warning("SLB 服务器组后端采集失败 %s - %s", group_id, exc)
        return []
    return [
        {
            "server_id": str(backend.get("ServerId") or backend.get("ServerIp") or ""),
            "address": str(backend.get("ServerIp") or ""),
            "port": str(backend.get("Port") or ""),
            "weight": backend.get("Weight"),
            "server_type": str(backend.get("Type") or "ecs"),
            "is_backup": False,
        }
        for backend in (payload.get("BackendServers") or {}).get("BackendServer") or []
    ]


def _collect_server_groups(account: str, load_balancer_id: str) -> list[dict]:
    """实例的服务器组：普通组（VServerGroup）与主备组（MasterSlave）是两个接口，合并返回。"""
    groups: list[dict] = []

    payload = slb_call(account, aliyunapi.slb.vserver_groups, LoadBalancerId=load_balancer_id)
    for group in (payload.get("VServerGroups") or {}).get("VServerGroup") or []:
        server_group_id = str(group.get("ServerGroupId") or "")
        if not server_group_id:
            continue
        groups.append(
            {
                "server_group_id": server_group_id,
                "name": str(group.get("VServerGroupName") or ""),
                "group_type": "vserver",
                "backends": _server_group_backends(account, group),
            }
        )

    payload = slb_call(account, aliyunapi.slb.master_slave_server_groups, LoadBalancerId=load_balancer_id)
    for group in (payload.get("MasterSlaveServerGroups") or {}).get("MasterSlaveServerGroup") or []:
        server_group_id = str(group.get("MasterSlaveServerGroupId") or "")
        if not server_group_id:
            continue
        groups.append(
            {
                "server_group_id": server_group_id,
                "name": str(group.get("MasterSlaveServerGroupName") or ""),
                "group_type": "master_slave",
                "backends": _server_group_backends(account, group),
            }
        )
    return groups


def collect_slb(account: str | None = None) -> list[dict]:
    """采集一个账号下所有 SLB 实例（含监听与服务器组）。

    ``account`` 未给时取配置里第一个凭据齐全的账号。单实例的子结构
    采集失败只 warning、实例本身照常返回，避免一个监听权限不足就让整批同步失败。
    """
    from core.integrations.config import load_aliyun_config

    cfg = load_aliyun_config()
    if not cfg["enabled"]:
        raise RuntimeError("阿里云未配置：请在后台「外部连接配置」中填写 region 与至少一套 AK/SK")
    account = account or next((name for name, cred in cfg["accounts"].items() if cred["access_key_id"] and cred["access_key_secret"]), "")

    # 修饰对象是账号级清单：采集一次，挂到每个实例上由落库侧按 profile_id 去重
    profiles = _collect_profiles(account)

    instances = []
    for entry in _pages(account):
        load_balancer_id = str(entry.get("LoadBalancerId") or "")
        if not load_balancer_id:
            continue
        instance = {
            "load_balancer_id": load_balancer_id,
            "load_balancer_name": entry.get("LoadBalancerName") or "",
            "load_balancer_status": entry.get("LoadBalancerStatus") or "",
            "business_status": entry.get("BusinessStatus") or "",
            "spec_type": entry.get("LoadBalancerSpec") or "",
            "address_type": entry.get("AddressType") or "",
            "region_id": entry.get("RegionId") or cfg["region"],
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
        try:
            instance["listeners"] = _collect_listeners(account, load_balancer_id)
        except Exception as exc:
            logger.warning("SLB 监听采集失败 %s - %s", load_balancer_id, exc)
            instance["listeners"] = []
        try:
            instance["server_groups"] = _collect_server_groups(account, load_balancer_id)
        except Exception as exc:
            logger.warning("SLB 服务器组采集失败 %s - %s", load_balancer_id, exc)
            instance["server_groups"] = []
        try:
            instance["backend_health"] = _collect_health_status(account, load_balancer_id, instance["listeners"])
        except Exception as exc:
            logger.warning("SLB 后端健康状态采集失败 %s - %s", load_balancer_id, exc)
            instance["backend_health"] = {}
        try:
            instance["rules"] = _collect_rules(account, load_balancer_id, instance["listeners"])
        except Exception as exc:
            logger.warning("SLB 转发规则采集失败 %s - %s", load_balancer_id, exc)
            instance["rules"] = []
        instance["profiles"] = profiles
        instances.append(instance)
    return instances
