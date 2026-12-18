"""软资产证据链（T4 详情展开）测试。

证据链按归一键反查配置行、产出资产页展开要展示的**全部参数**：域名资产
（FQDN）→ WideIP → 池 → 成员 → GTM 虚拟服务器 / GTM 服务器；负载均衡服务资产
（``VIP#port``）→ 虚拟服务器 → 池 → 成员，云 SLB 资产附监听段。这里锁住：
参数一个不少、归一键口径与归并一致（FQDN 归一 / ``VIP#port`` 精确匹配）、
断链点可见（found=False / vserver=None）、接口路由与 404。
"""

import pytest
from rest_framework import status as http_status
from rest_framework.test import APIClient

from assets.models import CIType, ConfigurationItem, Device, DeviceGroup, DeviceGroupMember, DomainAsset, LoadBalancerService
from configs.models import (
    AliyunLbBackendServer,
    AliyunLbListener,
    AliyunLbServerGroup,
    AliyunLoadBalancer,
    GtmPool,
    GtmServer,
    GtmVServer,
    GtmWideip,
    LtmPool,
    LtmPoolMember,
    LtmVirtualServer,
)
from configs.services.asset_evidence import domain_evidence, lb_service_evidence
from core.models import User

DOMAIN_EVIDENCE_URL = "/api/configs/domain-assets/{pk}/evidence/"
LB_EVIDENCE_URL = "/api/configs/load-balancer-services/{pk}/evidence/"

DOMAIN_PAYLOAD_KEYS = {"fqdn", "rtype", "scope", "sources"}
WIDEIP_KEYS = {"name", "rtype", "lb_mode", "pools"}
POOL_KEYS = {"name", "found", "lb_mode", "alternate_mode", "fallback_mode", "fallback_ip", "ttl", "monitor", "members"}
MEMBER_KEYS = {"server", "vserver", "status", "order", "ratio", "monitor", "target"}
VSERVER_KEYS = {"name", "ip_address", "port", "monitor", "enabled", "server"}
GTM_SERVER_KEYS = {"name", "datacenter", "monitor", "server_type"}
LB_SOURCE_KEYS = {"device", "virtual_server", "pool"}
VIRTUAL_SERVER_KEYS = {
    "name",
    "vs_address",
    "vs_port",
    "mask",
    "protocol",
    "status",
    "source",
    "snat_type",
    "pool",
    "snat_pool",
    "persist",
    "profiles",
    "rules",
}


def _api() -> APIClient:
    user, _ = User.objects.get_or_create(username="_t_ev_operator", defaults={"role": "operator"})
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _device(hostname: str, device_type: str = "gslb") -> Device:
    return Device.objects.create(hostname=hostname, device_type=device_type)


def _domain_asset(fqdn: str, rtype: str = "A", scope: str = DomainAsset.SCOPE_INTERNAL) -> DomainAsset:
    ci = ConfigurationItem.objects.create(ci_type=CIType.DOMAIN, name=f"{fqdn}#{rtype}#{scope}")
    return DomainAsset.objects.create(ci=ci, fqdn=fqdn, rtype=rtype, scope=scope)


def _mark_external(device: Device) -> None:
    """把设备加进「外网GTM」分组：证据链按内外网过滤时该设备的 WideIP 算外网。"""
    group, _ = DeviceGroup.objects.get_or_create(name="外网GTM", defaults={"group_type": "single"})
    DeviceGroupMember.objects.get_or_create(group=group, device=device, defaults={"device_role": "member"})


def _lb_asset(vip: str, port: str) -> LoadBalancerService:
    key = f"{vip}#{port}" if port else vip
    ci = ConfigurationItem.objects.create(ci_type=CIType.LOAD_BALANCER_SERVICE, name=key)
    return LoadBalancerService.objects.create(ci=ci, asset_key=key, vip=vip, port=port)


def _build_gtm_chain(device: Device) -> None:
    """一条 GTM 链路：WideIP（带池权重）→ 池（全参数）→ 成员（Saver 口径）→ 虚拟服务器"""
    GtmWideip.objects.create(
        device=device,
        name="www.example.com",
        rtype="A",
        lb_mode="topology",
        pools=[{"name": "pool_web", "order": 5, "ratio": 3}],
    )
    GtmPool.objects.create(
        device=device,
        name="pool_web",
        lb_mode="round-robin",
        alternate_mode="ratio",
        fallback_mode="return-to-dns",
        fallback_ip="192.0.2.9",
        ttl=60,
        monitor=["http", "tcp"],
        members=[
            {
                "server": "ltm-a",
                "vserver": "vs_80",
                "status": "enabled",
                "order": 1,
                "ratio": 2,
                "monitor": "gateway_icmp",
            },
            {"server": "ghost", "vserver": "vs_missing"},
        ],
    )
    server = GtmServer.objects.create(device=device, name="ltm-a", datacenter="dc1", monitor="gateway_icmp", server_type="bigip")
    GtmVServer.objects.create(device=device, server=server, name="vs_80", ip_address="10.1.1.1", port="80", monitor="tcp", enabled=True)


# ---------- 域名证据链 ----------


@pytest.mark.django_db
def test_domain_evidence_covers_all_gtm_parameters():
    """WideIP / 池 / 成员 / 虚拟服务器 / GTM 服务器的参数一个不少"""
    device = _device("ev-gtm-a")
    _build_gtm_chain(device)

    payload = domain_evidence("www.example.com")

    assert set(payload) == DOMAIN_PAYLOAD_KEYS
    assert len(payload["sources"]) == 1
    source = payload["sources"][0]
    assert source["device"] == "ev-gtm-a"
    wideip = source["wideip"]
    assert set(wideip) == WIDEIP_KEYS
    assert wideip["name"] == "www.example.com"
    assert wideip["rtype"] == "A"
    assert wideip["lb_mode"] == "topology"
    # 池条目带权重（pool_entries 的两种历史形态归一）
    assert wideip["pools"] == [{"name": "pool_web", "order": 5, "ratio": 3}]

    pool = source["pools"][0]
    assert set(pool) == POOL_KEYS
    assert (pool["lb_mode"], pool["alternate_mode"], pool["fallback_mode"]) == ("round-robin", "ratio", "return-to-dns")
    assert pool["fallback_ip"] == "192.0.2.9"
    assert pool["ttl"] == 60
    assert pool["monitor"] == ["http", "tcp"]

    enabled, missing = pool["members"]
    assert set(enabled) == MEMBER_KEYS
    assert (enabled["server"], enabled["vserver"]) == ("ltm-a", "vs_80")
    assert (enabled["status"], enabled["order"], enabled["ratio"], enabled["monitor"]) == ("enabled", 1, 2, "gateway_icmp")
    vserver = enabled["target"]
    assert set(vserver) == VSERVER_KEYS
    assert (vserver["name"], vserver["ip_address"], vserver["port"], vserver["monitor"], vserver["enabled"]) == (
        "vs_80",
        "10.1.1.1",
        "80",
        "tcp",
        True,
    )
    assert set(vserver["server"]) == GTM_SERVER_KEYS
    assert vserver["server"] == {"name": "ltm-a", "datacenter": "dc1", "monitor": "gateway_icmp", "server_type": "bigip"}
    # 断链点可见：成员有、虚拟服务器没有
    assert (missing["server"], missing["vserver"]) == ("ghost", "vs_missing")
    assert missing["target"] is None


@pytest.mark.django_db
def test_domain_evidence_normalizes_fqdn_and_keeps_raw_name():
    """域名大小写 / 尾点不影响命中；返回的 fqdn 是归一键，name 保留原始写法"""
    device = _device("ev-gtm-norm")
    GtmWideip.objects.create(device=device, name="WWW.Example.COM.", rtype="A", pools=[])

    payload = domain_evidence("www.example.com")

    assert payload["fqdn"] == "www.example.com"
    assert payload["sources"][0]["wideip"]["name"] == "WWW.Example.COM."


@pytest.mark.django_db
def test_domain_evidence_marks_missing_pool():
    """WideIP 引用了不存在的池：found=False、参数为空、成员为空"""
    device = _device("ev-gtm-nopool")
    GtmWideip.objects.create(device=device, name="nopool.example.com", rtype="A", pools=["pool_gone"])

    pool = domain_evidence("nopool.example.com")["sources"][0]["pools"][0]

    assert pool["found"] is False
    assert pool["lb_mode"] == ""
    assert pool["members"] == []


@pytest.mark.django_db
def test_domain_evidence_no_wideips_means_empty_sources():
    assert domain_evidence("ghost.example.com") == {"fqdn": "ghost.example.com", "rtype": "", "scope": "internal", "sources": []}


@pytest.mark.django_db
def test_domain_evidence_filters_by_rtype_and_scope():
    """证据链按资产维度（记录类型 / 内外网）过滤 WideIP：内外网分组决定归属"""
    internal = _device("ev-gtm-in")
    external = _device("ev-gtm-ext")
    _mark_external(external)
    GtmWideip.objects.create(device=internal, name="a.example.com", rtype="A", pools=[])
    GtmWideip.objects.create(device=external, name="a.example.com", rtype="A", pools=[])

    internal_payload = domain_evidence("a.example.com", "A", "internal")
    assert internal_payload["scope"] == "internal"
    assert [source["device"] for source in internal_payload["sources"]] == ["ev-gtm-in"]

    external_payload = domain_evidence("a.example.com", "A", "external")
    assert external_payload["scope"] == "external"
    assert [source["device"] for source in external_payload["sources"]] == ["ev-gtm-ext"]


# ---------- 负载均衡服务证据链 ----------


@pytest.mark.django_db
def test_lb_evidence_covers_all_ltm_parameters():
    """虚拟服务器 / 池 / 成员的参数一个不少"""
    device = _device("ev-ltm-a", device_type="slb")
    LtmVirtualServer.objects.create(
        device=device,
        name="vs_80",
        vs_address="10.1.1.1",
        vs_port="80",
        mask="255.255.255.255",
        protocol="tcp",
        status="enabled",
        source="0.0.0.0/0",
        snat_type="automap",
        pool="pool_web",
        snat_pool="snat_out",
        persist="persist_src",
        profiles=["http", "tcp"],
        rules=["irule_a"],
    )
    LtmPool.objects.create(device=device, name="pool_web", mode="round-robin", monitors=["http", "tcp"])
    LtmPoolMember.objects.create(device=device, pool_name="pool_web", name="node1", address="10.9.9.9", port="9090")

    payload = lb_service_evidence("10.1.1.1", "80")

    assert payload["asset_key"] == "10.1.1.1#80"
    assert len(payload["sources"]) == 1
    source = payload["sources"][0]
    assert set(source) == LB_SOURCE_KEYS
    assert source["device"] == "ev-ltm-a"
    virtual = source["virtual_server"]
    assert set(virtual) == VIRTUAL_SERVER_KEYS
    assert virtual["mask"] == "255.255.255.255"
    assert virtual["protocol"] == "tcp"
    assert virtual["source"] == "0.0.0.0/0"
    assert virtual["snat_type"] == "automap"
    assert virtual["snat_pool"] == "snat_out"
    assert virtual["persist"] == "persist_src"
    assert virtual["profiles"] == ["http", "tcp"]
    assert virtual["rules"] == ["irule_a"]
    pool = source["pool"]
    assert pool is not None
    assert pool["mode"] == "round-robin"
    assert pool["monitors"] == ["http", "tcp"]
    assert pool["members"] == [{"name": "node1", "address": "10.9.9.9", "port": "9090"}]


@pytest.mark.django_db
def test_lb_evidence_requires_exact_port():
    """归一键是 VIP#port：端口不同就是不同的服务资产，不匹配"""
    device = _device("ev-ltm-port", device_type="slb")
    LtmVirtualServer.objects.create(device=device, name="vs_80", vs_address="10.1.1.1", vs_port="80")

    assert lb_service_evidence("10.1.1.1", "443")["sources"] == []
    assert len(lb_service_evidence("10.1.1.1", "80")["sources"]) == 1


@pytest.mark.django_db
def test_lb_evidence_marks_missing_pool():
    """虚拟服务器引用了不存在的池：pool 为 None"""
    device = _device("ev-ltm-nopool", device_type="slb")
    LtmVirtualServer.objects.create(device=device, name="vs_80", vs_address="10.1.1.1", vs_port="80", pool="pool_gone")

    source = lb_service_evidence("10.1.1.1", "80")["sources"][0]

    assert source["pool"] is None


@pytest.mark.django_db
def test_lb_evidence_includes_cloud_listeners():
    """云 SLB 资产：按实例服务地址 + 监听端口匹配，附服务器组与后端"""
    lb = AliyunLoadBalancer.objects.create(
        load_balancer_id="lb-1",
        load_balancer_name="clb-prod",
        load_balancer_status="active",
        address="198.51.100.1",
        address_type="internet",
        network_type="classic",
        region_id="cn-hangzhou",
        vpc_id="vpc-1",
    )
    group = AliyunLbServerGroup.objects.create(load_balancer=lb, server_group_id="sg-1", name="web-servers", group_type="vserver")
    AliyunLbListener.objects.create(
        load_balancer=lb,
        port="443",
        protocol="https",
        status="running",
        backend_port="8443",
        server_group_id="sg-1",
        server_group_name="web-servers",
        description="web entry",
    )
    AliyunLbBackendServer.objects.create(server_group=group, server_id="i-1", address="172.16.0.1", port="8443", weight=100, server_type="ecs")
    AliyunLbBackendServer.objects.create(server_group=group, server_id="i-2", address="172.16.0.2", port="8443", weight=50, server_type="ecs", is_backup=True)

    payload = lb_service_evidence("198.51.100.1", "443")

    assert payload["sources"] == []
    assert len(payload["cloud"]) == 1
    cloud = payload["cloud"][0]
    assert cloud["load_balancer"]["load_balancer_id"] == "lb-1"
    assert cloud["load_balancer"]["address"] == "198.51.100.1"
    assert cloud["listener"]["protocol"] == "https"
    assert cloud["listener"]["backend_port"] == "8443"
    assert cloud["server_group"] == {"name": "web-servers", "group_type": "vserver"}
    assert [(b["address"], b["is_backup"]) for b in cloud["backends"]] == [("172.16.0.1", False), ("172.16.0.2", True)]


@pytest.mark.django_db
def test_lb_evidence_cloud_requires_matching_port():
    """监听端口不等于归一键端口时不匹配"""
    lb = AliyunLoadBalancer.objects.create(load_balancer_id="lb-2", address="198.51.100.2")
    AliyunLbListener.objects.create(load_balancer=lb, port="80", protocol="http")

    assert lb_service_evidence("198.51.100.2", "443")["cloud"] == []


# ---------- 接口 ----------


@pytest.mark.django_db
def test_domain_evidence_endpoint():
    device = _device("ev-api-gtm")
    _build_gtm_chain(device)
    asset = _domain_asset("www.example.com")

    res = _api().get(DOMAIN_EVIDENCE_URL.format(pk=asset.pk))

    assert res.status_code == 200, res.content
    body = res.json()
    assert body["fqdn"] == "www.example.com"
    assert body["sources"][0]["device"] == "ev-api-gtm"


@pytest.mark.django_db
def test_lb_evidence_endpoint():
    device = _device("ev-api-ltm", device_type="slb")
    LtmVirtualServer.objects.create(device=device, name="vs_443", vs_address="10.2.2.2", vs_port="443", protocol="tcp")
    asset = _lb_asset("10.2.2.2", "443")

    res = _api().get(LB_EVIDENCE_URL.format(pk=asset.pk))

    assert res.status_code == 200, res.content
    body = res.json()
    assert body["asset_key"] == "10.2.2.2#443"
    assert body["sources"][0]["virtual_server"]["vs_port"] == "443"


@pytest.mark.django_db
def test_evidence_endpoints_404_for_unknown_asset():
    assert _api().get(DOMAIN_EVIDENCE_URL.format(pk=999999)).status_code == http_status.HTTP_404_NOT_FOUND
    assert _api().get(LB_EVIDENCE_URL.format(pk=999999)).status_code == http_status.HTTP_404_NOT_FOUND
