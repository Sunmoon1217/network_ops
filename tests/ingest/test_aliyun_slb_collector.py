"""阿里云 SLB 采集器的归一形状：分页 / 监听属性 / 普通组 / 主备组 / 转发规则 / 单接口降级。

用假的 slb_call 驱动，不触网（真实调用需要云凭据，只在部署环境跑）。假响应按名称表的
API 动作名（``ApiSpec.action``）分发。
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


def _fake_call(overrides: dict | None = None):
    """按 API 动作名分发的假响应；overrides 可替换单个动作的响应。"""
    overrides = overrides or {}

    def call(account, spec, **params):
        assert spec.product == "Slb", f"名称表错配：{spec.product}/{spec.action}"
        name = spec.action
        if name in overrides:
            value = overrides[name]
            if isinstance(value, Exception):
                raise value
            return value
        if name == "DescribeLoadBalancers":
            return {"LoadBalancers": {"LoadBalancer": [BALANCER]}}
        if name == "DescribeLoadBalancerListeners":
            return {
                "Listeners": {
                    "Listener": [
                        {"ListenerPort": 443, "ListenerProtocol": "https", "Description": "web"},
                        {"ListenerPort": 80, "ListenerProtocol": "tcp"},
                    ]
                }
            }
        if name == "DescribeLoadBalancerHTTPSListenerAttribute":
            return {
                "Status": "running",
                "BackendServerPort": 8080,
                "Scheduler": "wrr",
                "HealthCheck": "on",
                "HealthCheckType": "http",
                "ServerCertificateId": "cert-1",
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
        raise AssertionError(f"未预期的 API 动作: {name}")

    return call


def _enable_aliyun():
    """让 collect_slb 认为阿里云已配置（真实凭据不参与，因为 slb_call 已被替换）。"""
    from core.models import IntegrationConfig, IntegrationCredential

    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou")
    IntegrationCredential.objects.create(config=row, name="采集", access_key_id="ak", access_key_secret="sk", is_default=True)


def test_collect_slb_normalizes_instance_listeners_and_groups(monkeypatch, db):
    _enable_aliyun()
    monkeypatch.setattr(collector, "slb_call", _fake_call())

    instances = collector.collect_slb()

    assert len(instances) == 1
    instance = instances[0]
    assert instance["load_balancer_id"] == "lb-xxxx"
    assert instance["address"] == "1.2.3.4"
    assert instance["spec_type"] == "slb.s2.small"

    https, tcp = instance["listeners"]
    assert (https["port"], https["protocol"], https["backend_port"]) == ("443", "HTTPS", "8080")
    assert https["certificate_id"] == "cert-1"
    assert https["server_group_id"] == "rsp-1"
    assert tcp["health_check"] == {"HealthCheck": "off"}

    groups = {group["server_group_id"]: group for group in instance["server_groups"]}
    assert groups["rsp-1"]["group_type"] == "vserver"
    assert groups["rsp-1"]["backends"][0]["server_id"] == "i-1"
    assert groups["rsp-ms-1"]["group_type"] == "master_slave"
    assert [backend["is_backup"] for backend in groups["rsp-ms-1"]["backends"]] == [False, True]

    # 健康状态按监听探测，同一后端多监听冲突时取最差
    assert instance["backend_health"] == {"i-1:8080": "abnormal"}

    # 转发规则只从七层监听采到，端口 / 协议按发起查询的监听补齐
    assert [(rule["rule_id"], rule["domain"], rule["url"], rule["server_group_id"]) for rule in instance["rules"]] == [
        ("rule-1", "www.example.com", "/api", "rsp-1"),
        ("rule-2", "www.example.com", "/old", "rsp-ms-1"),
    ]
    assert {rule["listener_port"] for rule in instance["rules"]} == {"443"}


def test_rules_failure_does_not_break_instance(monkeypatch, db):
    """转发规则拿不到（比如专有云网关没放行该动作）时，实例与监听照常返回。"""
    _enable_aliyun()
    monkeypatch.setattr(collector, "slb_call", _fake_call({"DescribeRules": RuntimeError("denied")}))

    instances = collector.collect_slb()

    assert instances[0]["rules"] == []
    assert instances[0]["listeners"]


def test_health_status_failure_leaves_it_empty(monkeypatch, db):
    """健康探测失败不等于后端不健康：状态留空，实例与后端照常返回。"""
    _enable_aliyun()
    monkeypatch.setattr(collector, "slb_call", _fake_call({"DescribeHealthStatus": RuntimeError("denied")}))

    instances = collector.collect_slb()

    assert instances[0]["backend_health"] == {}
    assert instances[0]["server_groups"]


def test_listener_attribute_failure_does_not_break_instance(monkeypatch, db):
    _enable_aliyun()
    monkeypatch.setattr(
        collector,
        "slb_call",
        _fake_call({"DescribeLoadBalancerHTTPSListenerAttribute": RuntimeError("denied")}),
    )

    instances = collector.collect_slb()

    assert len(instances) == 1
    https = instances[0]["listeners"][0]
    # 属性拿不到时仍保留监听端口与协议，只是附加字段为空
    assert (https["port"], https["protocol"], https["scheduler"]) == ("443", "HTTPS", "")


def test_server_group_failure_does_not_break_instance(monkeypatch, db):
    _enable_aliyun()
    monkeypatch.setattr(collector, "slb_call", _fake_call({"DescribeVServerGroups": RuntimeError("denied")}))

    instances = collector.collect_slb()

    assert instances[0]["server_groups"] == []


def test_collect_slb_requires_configured_account(db):
    with pytest.raises(RuntimeError, match="阿里云未配置"):
        collector.collect_slb()
