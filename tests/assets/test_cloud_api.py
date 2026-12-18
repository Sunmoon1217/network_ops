"""云资源缓存只读 API：VPC / VSwitch / 路由表 的列表、搜索、过滤、只读。"""

import pytest

from assets.models import AliyunVPC, AliyunVRouterTable, AliyunVSwitch

BASE = "/api/assets/"


@pytest.mark.django_db
def test_route_table_list_and_filter(api_client):
    AliyunVRouterTable.objects.create(
        route_table_id="vtb-1",
        route_table_name="main",
        vpc_id="vpc-1",
        vrouter_id="vrt-1",
        route_table_type="System",
        routes=[{"destination_cidr_block": "0.0.0.0/0", "next_hop_type": "NatGateway", "next_hop_id": "ngw-1"}],
        vswitch_ids=["vsw-1"],
    )
    AliyunVRouterTable.objects.create(route_table_id="vtb-2", route_table_name="custom", vpc_id="vpc-2", route_table_type="Custom")

    res = api_client.get(f"{BASE}aliyun-route-tables/")
    assert res.status_code == 200
    assert res.data["count"] == 2

    res = api_client.get(f"{BASE}aliyun-route-tables/", {"route_table_type": "Custom"})
    assert [row["route_table_id"] for row in res.data["results"]] == ["vtb-2"]

    res = api_client.get(f"{BASE}aliyun-route-tables/", {"vpc": "vpc-1"})
    assert [row["route_table_id"] for row in res.data["results"]] == ["vtb-1"]
    # 路由条目随行返回，前端展开面板直接用
    assert res.data["results"][0]["routes"][0]["next_hop_id"] == "ngw-1"

    res = api_client.get(f"{BASE}aliyun-route-tables/", {"search": "vtb-2"})
    assert res.data["count"] == 1


@pytest.mark.django_db
def test_vpc_and_vswitch_list(api_client):
    AliyunVPC.objects.create(vpc_id="vpc-1", vpc_name="prod", cidr_block="10.0.0.0/8")
    AliyunVSwitch.objects.create(vswitch_id="vsw-1", vswitch_name="web", vpc_id="vpc-1", cidr_block="10.0.1.0/24")
    AliyunVSwitch.objects.create(vswitch_id="vsw-2", vswitch_name="db", vpc_id="vpc-2", cidr_block="10.0.2.0/24")

    res = api_client.get(f"{BASE}aliyun-vpcs/")
    assert res.data["count"] == 1

    res = api_client.get(f"{BASE}aliyun-vswitches/", {"vpc": "vpc-1"})
    assert [row["vswitch_id"] for row in res.data["results"]] == ["vsw-1"]


@pytest.mark.django_db
def test_cloud_cache_endpoints_are_read_only(operator_client):
    AliyunVRouterTable.objects.create(route_table_id="vtb-1", vpc_id="vpc-1")

    assert operator_client.post(f"{BASE}aliyun-route-tables/", {}).status_code == 405
    assert operator_client.delete(f"{BASE}aliyun-route-tables/vtb-1/").status_code == 405
