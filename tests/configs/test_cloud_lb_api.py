"""云平台 SLB 配置行只读 API：列表 / 搜索 / 过滤 / 只读。

写入只由 manage.py sync_aliyun_slb 负责，这里锁住读侧契约。
"""

import pytest

from configs.services.cloud_lb import apply_aliyun_slb

BASE = "/api/configs/"


def _instance(load_balancer_id: str = "lb-xxxx", address: str = "1.2.3.4") -> dict:
    return {
        "load_balancer_id": load_balancer_id,
        "load_balancer_name": "prod-slb",
        "load_balancer_status": "active",
        "address": address,
        "vpc_id": "vpc-1",
        "region_id": "cn-hangzhou",
        "listeners": [
            {"port": "443", "protocol": "HTTPS", "status": "running", "server_group_id": "rsp-1", "tls_cipher_policy_id": "tls-1", "certificate_id": "cert-1"},
            {"port": "80", "protocol": "TCP", "status": "running", "server_group_id": "rsp-ms-1"},
        ],
        "server_groups": [
            {
                "server_group_id": "rsp-1",
                "name": "web-group",
                "group_type": "vserver",
                "backends": [{"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100}],
            },
            {
                "server_group_id": "rsp-ms-1",
                "name": "ha-group",
                "group_type": "master_slave",
                "backends": [
                    {"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100, "is_backup": False},
                    {"server_id": "i-3", "address": "10.0.0.3", "port": "8080", "weight": 100, "is_backup": True},
                ],
            },
        ],
        "profiles": [
            {"profile_id": "tls-1", "name": "tls-policy", "profile_type": "tls_cipher", "payload": {"tls_versions": ["TLSv1.2"]}},
        ],
    }


@pytest.mark.django_db
def test_instance_and_listener_list(api_client):
    apply_aliyun_slb([_instance()])

    res = api_client.get(f"{BASE}aliyun-load-balancers/")
    assert res.status_code == 200
    row = res.data["results"][0]
    assert (row["load_balancer_id"], row["address"], row["vpc_id"]) == ("lb-xxxx", "1.2.3.4", "vpc-1")

    res = api_client.get(f"{BASE}aliyun-lb-listeners/")
    assert res.status_code == 200
    assert res.data["count"] == 2
    by_port = {row["port"]: row for row in res.data["results"]}
    # 冗余组名直接进列表，不需要前端再查组表
    assert by_port["443"]["server_group_name"] == "web-group"
    assert by_port["80"]["server_group_name"] == "ha-group"


@pytest.mark.django_db
def test_server_group_list_exposes_type_and_backend_count(api_client):
    apply_aliyun_slb([_instance()])

    res = api_client.get(f"{BASE}aliyun-lb-server-groups/")
    assert res.status_code == 200
    rows = {row["server_group_id"]: row for row in res.data["results"]}
    assert rows["rsp-1"]["group_type"] == "vserver"
    assert rows["rsp-1"]["backend_count"] == 1
    assert rows["rsp-ms-1"]["group_type"] == "master_slave"
    assert rows["rsp-ms-1"]["backend_count"] == 2


@pytest.mark.django_db
def test_backend_filter_by_server_group_and_listener_filter(api_client):
    apply_aliyun_slb([_instance()])

    res = api_client.get(f"{BASE}aliyun-lb-backend-servers/", {"server_group": "rsp-ms-1"})
    assert res.data["count"] == 2
    assert {row["server_id"] for row in res.data["results"]} == {"i-1", "i-3"}

    res = api_client.get(f"{BASE}aliyun-lb-listeners/", {"load_balancer": "lb-xxxx"})
    assert res.data["count"] == 2

    res = api_client.get(f"{BASE}aliyun-lb-server-groups/", {"group_type": "master_slave"})
    assert [row["server_group_id"] for row in res.data["results"]] == ["rsp-ms-1"]


@pytest.mark.django_db
def test_cloud_lb_endpoints_are_read_only(operator_client):
    apply_aliyun_slb([_instance()])

    assert operator_client.post(f"{BASE}aliyun-lb-listeners/", {}).status_code == 405
    assert operator_client.delete(f"{BASE}aliyun-load-balancers/lb-xxxx/").status_code == 405


@pytest.mark.django_db
def test_protocol_and_profile_endpoints(api_client):
    apply_aliyun_slb([_instance()])

    res = api_client.get(f"{BASE}aliyun-protocols/", {"load_balancer": "lb-xxxx"})
    assert res.status_code == 200
    row = res.data["results"][0]
    assert (row["port"], row["protocol"]) == ("443", "HTTPS")
    assert row["tls_cipher_policy_id"] == "tls-1"
    assert row["load_balancer_id"] == "lb-xxxx"

    res = api_client.get(f"{BASE}aliyun-profiles/", {"profile_type": "tls_cipher"})
    assert res.status_code == 200
    assert [r["profile_id"] for r in res.data["results"]] == ["tls-1"]
    assert res.data["results"][0]["profile_type"] == "tls_cipher"
