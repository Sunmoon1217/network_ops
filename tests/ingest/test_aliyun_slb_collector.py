"""阿里云 SLB 采集器的归一形状：分页 / 监听属性 / 普通组 / 主备组 / 单接口降级。

用假的 slb_call 驱动，不触网（真实调用需要云凭据，只在部署环境跑）。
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
    """按请求类名分发的假 API；overrides 可替换单个响应。"""
    overrides = overrides or {}

    def call(account, request_cls, **params):
        # aliyunsdkslb 的 request 包导出的常是「模块」而非类，取末段比对
        name = request_cls.__name__.rsplit(".", 1)[-1]
        if name in overrides:
            value = overrides[name]
            if isinstance(value, Exception):
                raise value
            return value
        if name == "DescribeLoadBalancersRequest":
            return {"LoadBalancers": {"LoadBalancer": [BALANCER]}}
        if name == "DescribeLoadBalancerListenersRequest":
            return {
                "Listeners": {
                    "Listener": [
                        {"ListenerPort": 443, "ListenerProtocol": "https", "Description": "web"},
                        {"ListenerPort": 80, "ListenerProtocol": "tcp"},
                    ]
                }
            }
        if name == "DescribeLoadBalancerHTTPSListenerAttributeRequest":
            return {
                "Status": "running",
                "BackendServerPort": 8080,
                "Scheduler": "wrr",
                "HealthCheck": "on",
                "HealthCheckType": "http",
                "ServerCertificateId": "cert-1",
                "VServerGroupId": "rsp-1",
            }
        if name == "DescribeLoadBalancerTCPListenerAttributeRequest":
            return {"Status": "running", "Scheduler": "wrr", "HealthCheck": "off", "VServerGroupId": "rsp-1"}
        if name == "DescribeVServerGroupsRequest":
            return {"VServerGroups": {"VServerGroup": [{"ServerGroupId": "rsp-1", "VServerGroupName": "web-group"}]}}
        if name == "DescribeVServerGroupAttributeRequest":
            return {
                "BackendServers": {
                    "BackendServer": [
                        {"ServerId": "i-1", "ServerIp": "10.0.0.1", "Port": 8080, "Weight": 100, "Type": "ecs"},
                    ]
                }
            }
        if name == "DescribeMasterSlaveServerGroupsRequest":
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
        raise AssertionError(f"未预期的请求类: {name}")

    return call


def _enable_aliyun(monkeypatch):
    """让 collect_slb 认为阿里云已配置（真实凭据不参与，因为 slb_call 已被替换）。"""
    from django.conf import settings

    cfg = dict(settings.ALIYUN_CONFIG)
    cfg["enabled"] = True
    cfg["region"] = "cn-hangzhou"
    cfg["accounts"] = {"prod": {"access_key_id": "ak", "access_key_secret": "sk"}}
    monkeypatch.setattr(settings, "ALIYUN_CONFIG", cfg)


def test_collect_slb_normalizes_instance_listeners_and_groups(monkeypatch):
    _enable_aliyun(monkeypatch)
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


def test_listener_attribute_failure_does_not_break_instance(monkeypatch):
    _enable_aliyun(monkeypatch)
    monkeypatch.setattr(
        collector,
        "slb_call",
        _fake_call({"DescribeLoadBalancerHTTPSListenerAttributeRequest": RuntimeError("denied")}),
    )

    instances = collector.collect_slb()

    assert len(instances) == 1
    https = instances[0]["listeners"][0]
    # 属性拿不到时仍保留监听端口与协议，只是附加字段为空
    assert (https["port"], https["protocol"], https["scheduler"]) == ("443", "HTTPS", "")


def test_server_group_failure_does_not_break_instance(monkeypatch):
    _enable_aliyun(monkeypatch)
    monkeypatch.setattr(collector, "slb_call", _fake_call({"DescribeVServerGroupsRequest": RuntimeError("denied")}))

    instances = collector.collect_slb()

    assert instances[0]["server_groups"] == []


def test_collect_slb_requires_configured_account(monkeypatch):
    from django.conf import settings

    cfg = dict(settings.ALIYUN_CONFIG)
    cfg["enabled"] = False
    monkeypatch.setattr(settings, "ALIYUN_CONFIG", cfg)

    with pytest.raises(RuntimeError, match="阿里云未配置"):
        collector.collect_slb()
