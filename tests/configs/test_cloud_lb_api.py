"""云平台 SLB 配置行只读 API：列表 / 搜索 / 过滤 / 只读；顺带锁落库层的分层契约。

写入只由 SLB 同步链的 ``apply_*`` 负责（与任务拆分一一对应），这里锁住读侧契约
与账号范围 prune。监听清单 / 组清单 / 组后端 / 默认后端 / 协议参数按新链路分别落库。
"""

import pytest

from configs.models import AliyunLoadBalancer
from configs.services.cloud_lb import (
    apply_aliyun_group_backends,
    apply_aliyun_instance_backends,
    apply_aliyun_instance_health_rules,
    apply_aliyun_instances,
    apply_aliyun_listener_detail,
    apply_aliyun_profiles,
    apply_aliyun_server_groups,
)

BASE = "/api/configs/"
ACCOUNT = "prod/主账号"

INSTANCE = {
    "load_balancer_id": "lb-xxxx",
    "load_balancer_name": "prod-slb",
    "load_balancer_status": "active",
    "address": "1.2.3.4",
    "vpc_id": "vpc-1",
    "region_id": "cn-hangzhou",
}

LISTENERS = [
    {"load_balancer_id": "lb-xxxx", "port": "443", "protocol": "HTTPS", "status": "running", "server_group_id": "rsp-1"},
    {"load_balancer_id": "lb-xxxx", "port": "80", "protocol": "TCP", "status": "running", "server_group_id": "rsp-ms-1"},
]

GROUPS = [
    {"server_group_id": "rsp-1", "name": "web-group", "group_type": "vserver"},
    {"server_group_id": "rsp-ms-1", "name": "ha-group", "group_type": "master_slave"},
]

VSERVER_BACKENDS = [{"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100}]
MS_BACKENDS = [
    {"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100, "is_backup": False},
    {"server_id": "i-3", "address": "10.0.0.3", "port": "8080", "weight": 100, "is_backup": True},
]
DEFAULT_BACKENDS = [{"server_id": "i-9", "address": "10.0.0.9", "port": "9090", "weight": 50}]

CERTIFICATE = {"profile_id": "cert-1", "name": "wild", "payload": {"domain": "example.com"}}


def _seed(account: str = ACCOUNT):
    """按同步链的分层顺序落一套数据：实例行 → 监听清单 → 组清单 → 组后端 → 默认后端 → 修饰对象与监听详情。"""
    apply_aliyun_instances([INSTANCE], account=account)
    from configs.services.cloud_lb import apply_aliyun_listeners

    apply_aliyun_listeners(LISTENERS, account=account)
    apply_aliyun_server_groups("lb-xxxx", GROUPS)
    apply_aliyun_group_backends("rsp-1", VSERVER_BACKENDS)
    apply_aliyun_group_backends("rsp-ms-1", MS_BACKENDS)
    apply_aliyun_instance_backends("lb-xxxx", DEFAULT_BACKENDS)
    apply_aliyun_instance_health_rules(
        "lb-xxxx",
        {"i-1:8080": "abnormal"},
        [
            {"rule_id": "rule-1", "listener_port": "443", "listener_protocol": "https", "domain": "www.example.com", "url": "/api", "server_group_id": "rsp-1"},
            {"rule_id": "rule-2", "listener_port": "443", "listener_protocol": "https", "domain": "old.example.com", "url": "/", "server_group_id": "rsp-ms-1"},
        ],
    )
    apply_aliyun_profiles([CERTIFICATE], account=account, profile_type="server_certificate")
    apply_aliyun_listener_detail(
        "lb-xxxx",
        "443",
        "HTTPS",
        {"status": "running", "backend_port": "8080", "server_group_id": "rsp-1", "scheduler": "wrr", "tls_cipher_policy_id": "tls-1", "certificate_id": "cert-1"},
    )
    apply_aliyun_listener_detail("lb-xxxx", "80", "TCP", {"status": "running", "backend_port": "8080", "server_group_id": "rsp-ms-1"})


@pytest.mark.django_db
def test_instance_and_listener_list(api_client):
    _seed()

    res = api_client.get(f"{BASE}aliyun-load-balancers/")
    assert res.status_code == 200
    row = res.data["results"][0]
    assert (row["load_balancer_id"], row["address"], row["vpc_id"], row["account"]) == ("lb-xxxx", "1.2.3.4", "vpc-1", ACCOUNT)

    res = api_client.get(f"{BASE}aliyun-lb-listeners/")
    assert res.status_code == 200
    assert res.data["count"] == 2
    by_port = {row["port"]: row for row in res.data["results"]}
    # 冗余组名直接进列表，不需要前端再查组表
    assert by_port["443"]["server_group_name"] == "web-group"
    assert by_port["80"]["server_group_name"] == "ha-group"


@pytest.mark.django_db
def test_server_group_list_exposes_type_and_backend_count(api_client):
    _seed()

    res = api_client.get(f"{BASE}aliyun-lb-server-groups/")
    assert res.status_code == 200
    rows = {row["server_group_id"]: row for row in res.data["results"]}
    assert rows["rsp-1"]["group_type"] == "vserver"
    assert rows["rsp-1"]["backend_count"] == 1
    assert rows["rsp-ms-1"]["group_type"] == "master_slave"
    assert rows["rsp-ms-1"]["backend_count"] == 2


@pytest.mark.django_db
def test_backend_and_default_backend_endpoints(api_client):
    _seed()

    res = api_client.get(f"{BASE}aliyun-lb-backend-servers/", {"server_group": "rsp-ms-1"})
    assert res.data["count"] == 2
    assert {row["server_id"] for row in res.data["results"]} == {"i-1", "i-3"}

    # 实例默认后端（DescribeLoadBalancerAttribute 的 BackendServers）：按实例过滤
    res = api_client.get(f"{BASE}aliyun-lb-default-backends/", {"load_balancer": "lb-xxxx"})
    assert res.status_code == 200
    assert res.data["count"] == 1
    row = res.data["results"][0]
    assert (row["server_id"], row["port"], row["load_balancer_id"]) == ("i-9", "9090", "lb-xxxx")


@pytest.mark.django_db
def test_rule_list_filters_by_instance_and_target_group(api_client):
    _seed()

    res = api_client.get(f"{BASE}aliyun-lb-rules/", {"load_balancer": "lb-xxxx"})
    assert res.data["count"] == 2
    assert {row["domain"] for row in res.data["results"]} == {"www.example.com", "old.example.com"}

    res = api_client.get(f"{BASE}aliyun-lb-rules/", {"server_group": "rsp-ms-1"})
    assert [row["rule_id"] for row in res.data["results"]] == ["rule-2"]
    # 组名不入库，前端用组清单关联；接口只带出实例 ID 供跳转
    assert res.data["results"][0]["load_balancer_id"] == "lb-xxxx"


@pytest.mark.django_db
def test_cloud_lb_endpoints_are_read_only(operator_client):
    _seed()

    assert operator_client.post(f"{BASE}aliyun-lb-listeners/", {}).status_code == 405
    assert operator_client.delete(f"{BASE}aliyun-load-balancers/{AliyunLoadBalancer.objects.first().pk}/").status_code == 405


@pytest.mark.django_db
def test_protocol_and_profile_endpoints(api_client):
    _seed()

    res = api_client.get(f"{BASE}aliyun-protocols/", {"load_balancer": "lb-xxxx"})
    assert res.status_code == 200
    row = res.data["results"][0]
    assert (row["port"], row["protocol"]) == ("443", "HTTPS")
    assert row["tls_cipher_policy_id"] == "tls-1"
    assert row["load_balancer_id"] == "lb-xxxx"

    # 修饰对象是账号级清单：按类型过滤，account 随 fields=__all__ 输出
    res = api_client.get(f"{BASE}aliyun-profiles/", {"profile_type": "server_certificate"})
    assert res.status_code == 200
    assert [r["profile_id"] for r in res.data["results"]] == ["cert-1"]
    assert res.data["results"][0]["profile_type"] == "server_certificate"
    assert res.data["results"][0]["account"] == ACCOUNT


# 落库层契约：账号范围 prune 与多账号并存


@pytest.mark.django_db
def test_instance_prune_is_scoped_to_account():
    apply_aliyun_instances([INSTANCE], account=ACCOUNT)
    apply_aliyun_instances([dict(INSTANCE, load_balancer_id="lb-new")], account="test/子公司")

    # 主账号 prune 只删自己账号下的，别的账号资源不动
    apply_aliyun_instances([dict(INSTANCE, load_balancer_id="lb-xxxx")], account=ACCOUNT, prune=True)

    assert AliyunLoadBalancer.objects.filter(account=ACCOUNT, load_balancer_id="lb-xxxx").exists()
    assert AliyunLoadBalancer.objects.filter(account="test/子公司", load_balancer_id="lb-new").exists()


@pytest.mark.django_db
def test_instance_scoped_applies_require_existing_instance():
    apply_aliyun_instances([INSTANCE], account=ACCOUNT)
    from configs.services.cloud_lb import apply_aliyun_listeners

    apply_aliyun_listeners(LISTENERS, account=ACCOUNT)
    apply_aliyun_server_groups("lb-xxxx", GROUPS)

    # 实例不存在的监听被跳过（计数），组与默认后端按实例 / 组自然键抛 DoesNotExist
    result = apply_aliyun_listeners([{"load_balancer_id": "lb-missing", "port": "80", "protocol": "TCP"}], account=ACCOUNT)
    assert result == {"stored": 0, "skipped": 1}

    with pytest.raises(AliyunLoadBalancer.DoesNotExist):
        apply_aliyun_server_groups("lb-missing", GROUPS)
    with pytest.raises(AliyunLoadBalancer.DoesNotExist):
        apply_aliyun_instance_backends("lb-missing", DEFAULT_BACKENDS)


@pytest.mark.django_db
def test_listener_detail_upserts_protocol_and_group_name():
    _seed()

    # 详情再跑一轮（同一监听重复采集）也只更新，不重复建行
    assert apply_aliyun_listener_detail("lb-xxxx", "443", "HTTPS", {"status": "running", "scheduler": "wlc", "server_group_id": "rsp-1"}) is True

    from configs.models import AliyunProtocol

    listener = AliyunLoadBalancer.objects.get(load_balancer_id="lb-xxxx").listeners.get(port="443", protocol="HTTPS")
    protocol = AliyunProtocol.objects.get(listener=listener)
    assert protocol.scheduler == "wlc"
    assert listener.server_group_name == "web-group"
