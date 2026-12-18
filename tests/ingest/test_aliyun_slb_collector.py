"""阿里云 SLB 采集器的归一形状：清单层分页 / 详情层逐监听 / 账号级修饰对象 / 单接口降级。

用假的 slb_call 驱动，不触网（真实调用需要云凭据，只在部署环境跑）。假响应按名称表的
API 动作名（``ApiSpec.action``）分发，并记下每次调用的动作与参数，用来验证「清单层不按实例
循环」「四层监听不查转发规则」这类形状约束。
"""

import pytest

from ingest.collectors.aliyun import slb as collector

BALANCER = {
    "LoadBalancerId": "lb-xxxx",
    "LoadBalancerName": "prod-slb",
    "LoadBalancerStatus": "active",
    "BusinessStatus": "Normal",
    "LoadBalancerSpec": "slb.s2.small",
    "AddressType": "internet",
    "RegionId": "cn-hangzhou",
    "VpcId": "vpc-1",
    "VSwitchId": "vsw-1",
    "NetworkType": "vpc",
    "Address": "1.2.3.4",
    "AddressIPVersion": "ipv4",
    "InternetChargeType": "paybytraffic",
    "Bandwidth": 100,
    "ResourceGroupId": "rg-1",
    "CreateTime": "2026-01-02T03:04:05Z",
}

#: 账号级监听清单的两条：七层一条（有转发规则）、四层一条（没有）
LISTENER_ENTRIES = [
    {"ListenerPort": 443, "ListenerProtocol": "https", "Status": "running", "Description": "web", "LoadBalancerId": "lb-xxxx"},
    {"ListenerPort": 80, "ListenerProtocol": "tcp", "Status": "running", "LoadBalancerId": "lb-xxxx"},
]

#: 详情层的输入：清单层落库后读库拿到的监听行（归一键名，协议是库里的存法）
DETAIL_INPUT = [
    {"port": "443", "protocol": "HTTPS", "status": "running", "backend_port": "", "description": "web"},
    {"port": "80", "protocol": "TCP", "status": "running", "backend_port": "", "description": ""},
]


def _sequence_call(pages: list, calls: list):
    """按调用顺序返回预置响应（分页测试用）；同一动作的页数用完给空响应，避免死循环。"""

    def call(account, spec, **params):
        calls.append((spec.action, params))
        index = sum(1 for name, _ in calls if name == spec.action) - 1
        return pages[index] if index < len(pages) else {}

    return call


def _enable_aliyun(monkeypatch, overrides: dict | None = None, calls: list | None = None):
    """让采集器认为阿里云已配置并换上假通道（真实凭据不参与，slb_call 已被替换）。"""
    from core.models import IntegrationConfig, IntegrationCredential

    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou")
    IntegrationCredential.objects.create(config=row, name="采集", access_key_id="ak", access_key_secret="sk", is_default=True)
    monkeypatch.setattr(collector, "slb_call", _fake_call(overrides, calls))


def _fake_call(overrides: dict | None = None, calls: list | None = None):
    """按 API 动作名分发的假响应；overrides 可替换单个动作的响应（给 Exception 即模拟失败）。"""
    overrides = overrides or {}
    calls = calls if calls is not None else []

    def call(account, spec, **params):
        assert spec.product == "Slb", f"名称表错配：{spec.product}/{spec.action}"
        name = spec.action
        calls.append((name, params))
        if name in overrides:
            value = overrides[name]
            if isinstance(value, Exception):
                raise value
            return value
        if name == "DescribeLoadBalancers":
            return {"LoadBalancers": {"LoadBalancer": [BALANCER]}}
        if name == "DescribeLoadBalancerListeners":
            return {"Listeners": {"Listener": LISTENER_ENTRIES}}
        if name == "DescribeLoadBalancerHTTPSListenerAttribute":
            return {
                "Status": "running",
                "BackendServerPort": 8080,
                "Scheduler": "wrr",
                "HealthCheck": "on",
                "HealthCheckType": "http",
                "StickySession": "on",
                "CookieTimeout": 1800,
                "TLSCipherPolicy": "tls-1",
                "ServerCertificateId": "cert-1",
                "AclId": "acl-1",
                "VServerGroupId": "rsp-1",
            }
        if name == "DescribeLoadBalancerTCPListenerAttribute":
            return {"Status": "running", "Scheduler": "wrr", "HealthCheck": "off", "VServerGroupId": "rsp-1"}
        if name == "DescribeHealthStatus":
            # 同一后端在 80 下异常、在 443 下正常：归一时要取最差的那个
            status = "abnormal" if params.get("ListenerPort") == 80 else "normal"
            return {"BackendServers": {"BackendServer": [{"ServerId": "i-1", "Port": 8080, "ServerHealthStatus": status}]}}
        if name == "DescribeRules":
            # 转发规则只有七层监听有，四层监听走到这里就是采集器的协议过滤漏了
            assert params.get("ListenerProtocol") in ("http", "https"), f"四层监听不该查转发规则: {params}"
            return {
                "Rules": {
                    "Rule": [
                        {"RuleId": "rule-1", "RuleName": "web-rule", "Domain": "www.example.com", "Url": "/api", "VServerGroupId": "rsp-1"},
                        {"RuleId": "rule-2", "RuleName": "default-rule", "Domain": "www.example.com", "Url": "/old", "VServerGroupId": "rsp-ms-1"},
                    ]
                }
            }
        if name == "DescribeVServerGroups":
            return {"VServerGroups": {"VServerGroup": [{"ServerGroupId": "rsp-1", "VServerGroupName": "web-group"}]}}
        if name == "DescribeVServerGroupAttribute":
            return {
                "BackendServers": {
                    "BackendServer": [
                        {"ServerId": "i-1", "ServerIp": "10.0.0.1", "Port": 8080, "Weight": 100, "Type": "ecs"},
                    ]
                }
            }
        if name == "DescribeMasterSlaveServerGroups":
            return {
                "MasterSlaveServerGroups": {
                    "MasterSlaveServerGroup": [
                        {
                            "MasterSlaveServerGroupId": "rsp-ms-1",
                            "MasterSlaveServerGroupName": "ha-group",
                            "MasterSlaveBackendServers": {
                                "MasterSlaveBackendServer": [
                                    {"ServerId": "i-1", "ServerIp": "10.0.0.1", "Port": 8080, "Weight": 100, "IsBackup": False},
                                    {"ServerId": "i-3", "ServerIp": "10.0.0.3", "Port": 8080, "Weight": 100, "IsBackup": True},
                                ]
                            },
                        }
                    ]
                }
            }
        if name == "DescribeAccessControlLists":
            return {"Acls": {"Acl": [{"AclId": "acl-1", "AclName": "white-list", "AddressIPVersion": "ipv4", "AclEntries": {"AclEntry": [{"AclEntryIP": "1.1.1.1/32"}]}}]}}
        if name == "DescribeServerCertificates":
            return {
                "ServerCertificates": {
                    "ServerCertificate": [{"ServerCertificateId": "cert-1", "ServerCertificateName": "wildcard", "CommonName": "*.example.com", "Fingerprint": "aa:bb"}]
                }
            }
        raise AssertionError(f"未预期的 API 动作: {name}")

    return call


# ── 清单层：账号级一次翻页 ─────────────────────────────────────────────


def test_collect_load_balancers_only_touches_instance_api(monkeypatch, db):
    """实例清单只调 DescribeLoadBalancers：监听与服务器组属别的任务，不在这里顺手带。"""
    calls: list = []
    _enable_aliyun(monkeypatch, calls=calls)

    instances = collector.collect_load_balancers()

    assert [name for name, _ in calls] == ["DescribeLoadBalancers"]
    assert len(instances) == 1
    instance = instances[0]
    assert (instance["load_balancer_id"], instance["address"], instance["spec_type"]) == ("lb-xxxx", "1.2.3.4", "slb.s2.small")
    assert instance["region_id"] == "cn-hangzhou"


def test_paged_walks_every_page(monkeypatch, db):
    """PageNumber 翻页要走到短页为止：只取第一页等于漏掉后面的实例。"""
    calls: list = []
    _enable_aliyun(monkeypatch)
    monkeypatch.setattr(collector, "PAGE_SIZE", 1)
    pages = [
        {"LoadBalancers": {"LoadBalancer": [dict(BALANCER, LoadBalancerId="lb-1")]}},
        {"LoadBalancers": {"LoadBalancer": [dict(BALANCER, LoadBalancerId="lb-2")]}},
    ]
    monkeypatch.setattr(collector, "slb_call", _sequence_call(pages, calls))

    instances = collector.collect_load_balancers()

    assert [instance["load_balancer_id"] for instance in instances] == ["lb-1", "lb-2"]
    # 满页之后还要再翻一次：第三页拿到空响应（短页）才算翻完
    assert [params["PageNumber"] for _, params in calls] == [1, 2, 3]


def test_collect_listeners_walks_next_token_pages(monkeypatch, db):
    """监听走 MaxResults / NextToken：不带 LoadBalancerId，一次翻完账号级全量。"""
    calls: list = []
    _enable_aliyun(monkeypatch)
    pages = [
        {"Listeners": {"Listener": [LISTENER_ENTRIES[0]]}, "NextToken": "t2"},
        {"Listeners": {"Listener": [LISTENER_ENTRIES[1]]}},
    ]
    monkeypatch.setattr(collector, "slb_call", _sequence_call(pages, calls))

    listeners = collector.collect_listeners()

    assert [(listener["load_balancer_id"], listener["port"], listener["protocol"]) for listener in listeners] == [
        ("lb-xxxx", "443", "HTTPS"),
        ("lb-xxxx", "80", "TCP"),
    ]
    assert [name for name, _ in calls] == ["DescribeLoadBalancerListeners"] * 2
    # 第一页不带 NextToken，拿到 token 后第二页才带上；每页都限了 MaxResults
    assert "NextToken" not in calls[0][1]
    assert calls[1][1]["NextToken"] == "t2"
    assert all(params["MaxResults"] == collector.MAX_RESULTS for _, params in calls)


def test_collect_listeners_drops_unusable_entries(monkeypatch, db):
    """没有实例 ID 或没有端口的监听无处可挂，直接丢掉（落库时按实例归组）。"""
    _enable_aliyun(monkeypatch, {"DescribeLoadBalancerListeners": {"Listeners": {"Listener": [{"ListenerPort": 80}, {"ListenerProtocol": "tcp"}]}}})

    assert collector.collect_listeners() == []


def test_collect_acls_and_certificates_are_account_level(monkeypatch, db):
    """ACL 与证书是账号级资源：profile 形状里没有 load_balancer_id，也不按实例查。"""
    calls: list = []
    _enable_aliyun(monkeypatch, calls=calls)

    acls = collector.collect_acls()
    certs = collector.collect_server_certificates()

    assert (acls[0]["profile_id"], acls[0]["profile_type"]) == ("acl-1", "acl")
    assert "load_balancer_id" not in acls[0]
    assert (certs[0]["profile_id"], certs[0]["profile_type"]) == ("cert-1", "server_certificate")
    assert certs[0]["payload"]["common_name"] == "*.example.com"
    assert [name for name, _ in calls] == ["DescribeAccessControlLists", "DescribeServerCertificates"]


# ── 详情层：按实例、按监听 ─────────────────────────────────────────────


def test_collect_instance_detail_normalizes_listeners_and_groups(monkeypatch, db):
    _enable_aliyun(monkeypatch)

    detail = collector.collect_instance_detail(None, "lb-xxxx", DETAIL_INPUT)

    https, tcp = detail["listeners"]
    assert (https["port"], https["protocol"], https["backend_port"]) == ("443", "HTTPS", "8080")
    assert https["certificate_id"] == "cert-1"
    assert https["server_group_id"] == "rsp-1"
    assert https["cookie_timeout"] == 1800
    assert tcp["health_check"] == {"HealthCheck": "off"}

    groups = {group["server_group_id"]: group for group in detail["server_groups"]}
    assert groups["rsp-1"]["group_type"] == "vserver"
    assert groups["rsp-1"]["backends"][0]["server_id"] == "i-1"
    assert groups["rsp-ms-1"]["group_type"] == "master_slave"
    assert [backend["is_backup"] for backend in groups["rsp-ms-1"]["backends"]] == [False, True]

    # 健康状态按监听探测，同一后端多监听冲突时取最差
    assert detail["backend_health"] == {"i-1:8080": "abnormal"}

    # 转发规则只从七层监听采到，端口 / 协议按发起查询的监听补齐
    assert [(rule["rule_id"], rule["domain"], rule["url"], rule["server_group_id"]) for rule in detail["rules"]] == [
        ("rule-1", "www.example.com", "/api", "rsp-1"),
        ("rule-2", "www.example.com", "/old", "rsp-ms-1"),
    ]
    assert {rule["listener_port"] for rule in detail["rules"]} == {"443"}


def test_detail_without_listeners_skips_per_listener_apis(monkeypatch, db):
    """没有监听就没有可查的对象：健康与规则接口一次都不该调。"""
    calls: list = []
    _enable_aliyun(monkeypatch, calls=calls)

    detail = collector.collect_instance_detail(None, "lb-xxxx", [])

    assert detail["listeners"] == []
    assert detail["backend_health"] == {}
    assert detail["rules"] == []
    assert "DescribeHealthStatus" not in [name for name, _ in calls]
    assert "DescribeRules" not in [name for name, _ in calls]


def test_rules_failure_does_not_break_detail(monkeypatch, db):
    """转发规则拿不到（比如专有云网关没放行该动作）时，监听与服务器组照常返回。"""
    _enable_aliyun(monkeypatch, {"DescribeRules": RuntimeError("denied")})

    detail = collector.collect_instance_detail(None, "lb-xxxx", DETAIL_INPUT)

    assert detail["rules"] == []
    assert detail["listeners"]


def test_health_status_failure_leaves_it_empty(monkeypatch, db):
    """健康探测失败不等于后端不健康：状态留空，监听与服务器组照常返回。"""
    _enable_aliyun(monkeypatch, {"DescribeHealthStatus": RuntimeError("denied")})

    detail = collector.collect_instance_detail(None, "lb-xxxx", DETAIL_INPUT)

    assert detail["backend_health"] == {}
    assert detail["server_groups"]


def test_listener_attribute_failure_keeps_identity_fields(monkeypatch, db):
    """属性接口挂掉时仍保留监听端口与协议，只是附加字段为空。"""
    _enable_aliyun(monkeypatch, {"DescribeLoadBalancerHTTPSListenerAttribute": RuntimeError("denied")})

    detail = collector.collect_instance_detail(None, "lb-xxxx", DETAIL_INPUT)

    https = detail["listeners"][0]
    assert (https["port"], https["protocol"], https["scheduler"]) == ("443", "HTTPS", "")
    # 属性整块没失败（TCP 那条还在），健康与规则继续按补完的监听查
    assert detail["backend_health"] == {"i-1:8080": "abnormal"}


def test_server_group_failure_does_not_break_detail(monkeypatch, db):
    _enable_aliyun(monkeypatch, {"DescribeVServerGroups": RuntimeError("denied")})

    detail = collector.collect_instance_detail(None, "lb-xxxx", DETAIL_INPUT)

    assert detail["server_groups"] == []
    assert detail["listeners"]


def test_backend_attribute_failure_leaves_group_without_backends(monkeypatch, db):
    """单个组的后端查不到只影响那个组：组行照常返回，后端列表为空。"""
    _enable_aliyun(monkeypatch, {"DescribeVServerGroupAttribute": RuntimeError("denied")})

    groups = {group["server_group_id"]: group for group in collector.collect_instance_detail(None, "lb-xxxx", DETAIL_INPUT)["server_groups"]}

    assert groups["rsp-1"]["backends"] == []
    assert groups["rsp-ms-1"]["backends"]


# ── 账号解析 ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "collect",
    [collector.collect_load_balancers, collector.collect_listeners, collector.collect_acls, collector.collect_server_certificates, collector.collect_instance_detail],
)
def test_collect_requires_configured_account(db, collect):
    with pytest.raises(RuntimeError, match="阿里云未配置"):
        collect()


def test_resolve_account_rejects_unknown_account(db):
    """显式指定的账号必须在配置里且 AK/SK 齐全：写错名字要当场报，别拿空 AK 去打云。"""
    from core.models import IntegrationConfig, IntegrationCredential

    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou")
    IntegrationCredential.objects.create(config=row, name="采集", access_key_id="ak", access_key_secret="sk", is_default=True)

    assert collector.resolve_account() == ("prod", "cn-hangzhou")
    with pytest.raises(RuntimeError, match="凭据不全"):
        collector.resolve_account("不存在的账号")
