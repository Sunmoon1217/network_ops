"""阿里云 SLB 采集：只调 API、归一成可 JSON 序列化的 dict，不碰数据库。

**分两层采集**，因为两者的调用形状根本不同：

- 清单层（实例 / 监听 / ACL / 证书）走分页接口**一次拿账号级全量**——``DescribeLoadBalancerListeners``
  的 ``LoadBalancerId`` 是可选的，不带它就一次翻完全账号监听，省掉「每实例一次」的那一轮；
- 详情层（服务器组 / 监听属性 / 后端健康 / 转发规则）只能按实例、甚至按监听查，所以按实例扇出。

调用的 API 只引用 core 的名称表（``aliyunapi.slb.*``），本模块不 import 产品 SDK；
出站通道与名称表见 handbook/integrations.md「阿里云通道」。落库在
``configs.services.cloud_lb``（写入权归 configs），投递拓扑见 ``ingest.tasks`` 的阿里云 SLB 段。
调用的接口与归一形状（listeners / server_groups 的字段来源）见 handbook/assets.md「云平台 SLB」。
"""

from __future__ import annotations

from logging import getLogger
from typing import Any

from core.integrations.aliyun import ApiSpec, aliyunapi, slb_call

logger = getLogger(__name__)

#: PageNumber 分页每页条数（DescribeLoadBalancers / ACL / 服务器证书）
PAGE_SIZE = 100

#: NextToken 分页每页条数（DescribeLoadBalancerListeners 是账号级接口，走 MaxResults / NextToken）
MAX_RESULTS = 500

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


def resolve_account(account: str | None = None) -> tuple[str, str]:
    """解析出可用的账号名与 region；``account`` 未给时取第一个凭据齐全的账号。

    Args:
        account: 账号名（``IntegrationConfig.instance``）。显式给了就**必须**是配置里凭据齐全的
            账号——写错的账号名会在这里直接报错，而不是拿着空 AK 去打云拿一个看不懂的签名错误。

    Returns:
        ``(account, region)``——region 供实例行在云侧未返回 ``RegionId`` 时兜底。

    Raises:
        RuntimeError: 阿里云未配置，或指定账号不存在 / 凭据不全。
    """
    from core.integrations.config import load_aliyun_config

    cfg = load_aliyun_config()
    if not cfg["enabled"]:
        raise RuntimeError("阿里云未配置：请在后台「外部连接配置」中填写 region 与至少一套 AK/SK")
    accounts = cfg["accounts"]
    account = account or next((name for name, cred in accounts.items() if cred["access_key_id"] and cred["access_key_secret"]), "")
    cred = accounts.get(account) or {}
    if not (cred.get("access_key_id") and cred.get("access_key_secret")):
        raise RuntimeError(f"阿里云账号 {account or '(空)'} 未配置或凭据不全：请在后台「外部连接配置」为该 instance 填写完整 AK/SK")
    return account, cfg["region"]


def _paged(account: str, spec: ApiSpec, group_key: str, item_key: str, **params: Any) -> list[dict]:
    """按 PageNumber / PageSize 翻页取全量（实例 / ACL / 服务器证书三个清单接口同构）。"""
    items: list[dict] = []
    page = 1
    while True:
        payload = slb_call(account, spec, PageNumber=page, PageSize=PAGE_SIZE, **params)
        batch = (payload.get(group_key) or {}).get(item_key) or []
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            return items
        page += 1


def _token_paged(account: str, spec: ApiSpec, group_key: str, item_key: str, **params: Any) -> list[dict]:
    """按 MaxResults / NextToken 翻页取全量（监听接口没有 PageNumber，只认 NextToken）。"""
    items: list[dict] = []
    token = ""
    while True:
        call_params: dict[str, Any] = {**params, "MaxResults": MAX_RESULTS}
        if token:
            call_params["NextToken"] = token
        payload = slb_call(account, spec, **call_params)
        items.extend((payload.get(group_key) or {}).get(item_key) or [])
        # 无 NextToken 即最后一页；只按 token 判结束，不按条数（账号级接口末页可能正好给满）
        token = str(payload.get("NextToken") or "")
        if not token:
            return items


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


def _listener_from_api(entry: dict, load_balancer_id: str = "") -> dict:
    """监听清单归一：只含 ``DescribeLoadBalancerListeners`` 给的字段。

    ``load_balancer_id`` 在账号级翻页时由应答自带，按实例查时由调用方补。
    """
    return {
        "load_balancer_id": load_balancer_id or str(entry.get("LoadBalancerId") or ""),
        "port": str(entry.get("ListenerPort") or ""),
        "protocol": str(entry.get("ListenerProtocol") or "").upper(),
        "status": str(entry.get("Status") or ""),
        "backend_port": str(entry.get("BackendServerPort") or ""),
        "description": str(entry.get("Description") or ""),
    }


def _with_attribute(listener: dict, attribute: dict) -> dict:
    """在监听清单上补属性接口的字段：关联服务器组与全部协议参数（落 ``AliyunProtocol``）。

    属性接口拿不到时保留清单里的身份字段、附加字段留空——「没采到」不等于「不配」。
    """
    protocol = str(listener.get("protocol") or "")
    return {
        **listener,
        # 身份与关联（落 AliyunLbListener）
        "status": attribute.get("Status") or listener.get("status") or "",
        "backend_port": str(attribute.get("BackendServerPort") or listener.get("backend_port") or ""),
        "server_group_id": str(attribute.get("VServerGroupId") or ""),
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


def collect_listeners(account: str | None = None) -> list[dict]:
    """账号级监听清单：一次 NextToken 翻页拿全量，每项带 ``load_balancer_id``。

    ``DescribeLoadBalancerListeners`` 的 ``LoadBalancerId`` 是可选的，不带就返回账号下全部监听，
    所以清单层**不需要逐实例调用**（旧实现每实例一次，是同步慢的主因之一）。调度 / 健康检查 /
    证书 / 关联服务器组不在这里，属详情层的属性接口。
    """
    account, _ = resolve_account(account)
    entries = _token_paged(account, aliyunapi.slb.listeners, "Listeners", "Listener")
    listeners = [_listener_from_api(entry) for entry in entries]
    return [listener for listener in listeners if listener["load_balancer_id"] and listener["port"]]


def _listener_details(account: str, load_balancer_id: str, listeners: list[dict]) -> list[dict]:
    """逐监听补属性：状态 / 调度 / 健康检查 / 证书 / 关联服务器组都来自属性接口。

    Args:
        listeners: 该实例的监听清单（清单层落库后读库传入，归一键名）。

    Returns:
        与入参同序、每项补齐协议参数的 dict；单监听属性失败只 warning，该监听附加字段留空。
    """
    details = []
    for listener in listeners:
        port = str(listener.get("port") or "")
        if not port:
            continue
        protocol = str(listener.get("protocol") or "").upper()
        attribute = _listener_attribute(account, load_balancer_id, protocol, port)
        details.append(_with_attribute({**listener, "load_balancer_id": load_balancer_id, "protocol": protocol}, attribute))
    return details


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


def collect_acls(account: str | None = None) -> list[dict]:
    """账号级访问控制列表清单，归一成 profile 形状（``profile_type=acl``）。

    接口不带 ``LoadBalancerId``（账号级资源），所以独立成一个任务、一次翻页采完，不再每个实例
    重复拿同一份清单。失败**直接抛出**由任务侧记失败记录——清单层是独立任务，不再需要
    「吞掉异常保住其余部分」那套兜底。
    """
    account, _ = resolve_account(account)
    profiles = []
    for acl in _paged(account, aliyunapi.slb.acls, "Acls", "Acl"):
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
    return profiles


def collect_server_certificates(account: str | None = None) -> list[dict]:
    """账号级服务器证书清单，归一成 profile 形状（``profile_type=server_certificate``）。

    TLS 加密策略（``ListTLSCipherPolicies``）不在采集范围内：现场环境该动作不可用。监听上绑定的
    策略 ID 不受影响，它来自监听属性接口的 ``TLSCipherPolicy``。
    """
    account, _ = resolve_account(account)
    profiles = []
    for cert in _paged(account, aliyunapi.slb.server_certificates, "ServerCertificates", "ServerCertificate"):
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


def collect_load_balancers(account: str | None = None) -> list[dict]:
    """账号级实例清单：只含实例级字段，不含监听与服务器组。

    ``account`` 未给时取配置里第一个凭据齐全的账号。监听由 ``collect_listeners`` 一次拿全量，
    服务器组 / 监听属性 / 健康状态 / 转发规则由 ``collect_instance_detail`` 按实例采集，
    任务侧按 ``load_balancer_id`` 关联——清单层因此不必逐实例调用。
    """
    account, region = resolve_account(account)
    instances = []
    for entry in _paged(account, aliyunapi.slb.list, "LoadBalancers", "LoadBalancer"):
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
                "region_id": entry.get("RegionId") or region,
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


def collect_instance_detail(account: str | None = None, load_balancer_id: str = "", listeners: list[dict] | None = None) -> dict:
    """单实例详情：监听属性、服务器组与后端、后端健康状态、转发规则。

    Args:
        account: 账号名，未给时取配置里第一个凭据齐全的账号。
        load_balancer_id: 实例 ID，详情接口都以它为入参。
        listeners: 该实例的监听清单（清单层落库后读库传入，归一键名）。健康状态与转发规则
            都只能按监听查，没有监听就没有可查的对象。

    Returns:
        ``{"listeners": [...], "server_groups": [...], "backend_health": {...}, "rules": [...]}``。
        四块各自兜异常：专有云网关没放行某个动作时只 warning、该块留空，不拖垮其余三块。
    """
    account, _ = resolve_account(account)
    detail: dict = {"listeners": [], "server_groups": [], "backend_health": {}, "rules": []}
    try:
        detail["listeners"] = _listener_details(account, load_balancer_id, listeners or [])
    except Exception as exc:
        logger.warning("SLB 监听属性采集失败 %s - %s", load_balancer_id, exc)
    try:
        detail["server_groups"] = _collect_server_groups(account, load_balancer_id)
    except Exception as exc:
        logger.warning("SLB 服务器组采集失败 %s - %s", load_balancer_id, exc)

    # 健康与规则都按监听查：用补完属性的监听（协议以属性接口为准），属性整块失败时退回入参清单
    probed = detail["listeners"] or list(listeners or [])
    try:
        detail["backend_health"] = _collect_health_status(account, load_balancer_id, probed)
    except Exception as exc:
        logger.warning("SLB 后端健康状态采集失败 %s - %s", load_balancer_id, exc)
    try:
        detail["rules"] = _collect_rules(account, load_balancer_id, probed)
    except Exception as exc:
        logger.warning("SLB 转发规则采集失败 %s - %s", load_balancer_id, exc)
    return detail
