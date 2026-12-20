"""阿里云路由表缓存：落库、幂等、prune、采集归一。"""

import pytest

from assets.models import AliyunVRouterTable
from assets.services.cloud_vpc import apply_aliyun_route_tables
from ingest.collectors.aliyun import vpc as vpc_collector


def _table(**overrides) -> dict:
    table = {
        "route_table_id": "vtb-1",
        "route_table_name": "main",
        "vrouter_id": "vrt-1",
        "vpc_id": "vpc-1",
        "route_table_type": "System",
        "description": "默认路由表",
        "resource_group_id": "rg-1",
        "creation_time": "2026-01-02T03:04:05Z",
        "vswitch_ids": ["vsw-1", "vsw-2"],
        "routes": [
            {
                "destination_cidr_block": "0.0.0.0/0",
                "type": "Custom",
                "next_hop_type": "NatGateway",
                "next_hop_id": "ngw-1",
                "next_hop_ip": "",
                "status": "Available",
                "description": "默认出口",
            }
        ],
    }
    table.update(overrides)
    return table


@pytest.mark.django_db
def test_route_table_is_saved():
    stats = apply_aliyun_route_tables([_table()])

    assert (stats.created, stats.updated, stats.deleted) == (1, 0, 0)
    row = AliyunVRouterTable.objects.get()
    assert (row.route_table_id, row.vpc_id, row.vrouter_id) == ("vtb-1", "vpc-1", "vrt-1")
    assert row.route_table_type == "System"
    assert row.creation_time is not None
    assert row.vswitch_ids == ["vsw-1", "vsw-2"]
    assert row.routes and row.routes[0]["next_hop_id"] == "ngw-1"


@pytest.mark.django_db
def test_route_table_sync_is_idempotent():
    apply_aliyun_route_tables([_table()])
    stats = apply_aliyun_route_tables([_table()])

    assert (stats.created, stats.updated) == (0, 1)
    assert AliyunVRouterTable.objects.count() == 1


@pytest.mark.django_db
def test_prune_deletes_absent_tables_but_empty_batch_keeps_rows():
    apply_aliyun_route_tables([_table()])

    assert apply_aliyun_route_tables([], prune=True).deleted == 0
    assert AliyunVRouterTable.objects.count() == 1

    stats = apply_aliyun_route_tables([_table(route_table_id="vtb-2", vpc_id="vpc-2")], prune=True)
    assert stats.deleted == 1
    assert list(AliyunVRouterTable.objects.values_list("route_table_id", flat=True)) == ["vtb-2"]


def _fake_api(overrides: dict | None = None):
    """假 AliyunASAPI：按 API 短名称分发，应答按信封同层约定构造。"""
    overrides = overrides or {}

    class FakeASAPI:
        region = "cn-hangzhou"

        def __init__(self, account: str):
            self.account = account

        def call(self, api_def, **params):
            if api_def.name in overrides:
                value = overrides[api_def.name]
                if isinstance(value, Exception):
                    raise value
                return {"asapiSuccess": True, **value}
            if api_def.name == "vpc_route_table_list":
                return {
                    "asapiSuccess": True,
                    "RouteTables": {
                        "RouteTable": [
                            {
                                "RouteTableId": "vtb-1",
                                "RouteTableName": "main",
                                "VRouterId": "vrt-1",
                                "VpcId": "vpc-1",
                                "RouteTableType": "Custom",
                                "Description": "自定义",
                                "CreationTime": "2026-01-02T03:04:05Z",
                                "VSwitchIds": {"VSwitchId": ["vsw-1"]},
                                "RouteEntrys": {
                                    "RouteEntry": [
                                        {
                                            "DestinationCidrBlock": "10.0.0.0/8",
                                            "Type": "Custom",
                                            "NextHopType": "Instance",
                                            "NextHopId": "i-1",
                                            "Status": "Available",
                                        }
                                    ]
                                },
                            }
                        ]
                    },
                }
            raise AssertionError(f"未预期的 API: {api_def.name}")

    return FakeASAPI


def _enable_aliyun():
    from core.models import IntegrationConfig, IntegrationCredential

    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou")
    IntegrationCredential.objects.create(config=row, name="采集", access_key_id="ak", access_key_secret="sk", is_default=True)


def test_collect_route_tables_normalizes_entries(monkeypatch, db):
    _enable_aliyun()
    monkeypatch.setattr(vpc_collector, "AliyunASAPI", _fake_api())

    tables = vpc_collector.collect_route_tables()

    assert len(tables) == 1
    table = tables[0]
    assert (table["route_table_id"], table["route_table_type"]) == ("vtb-1", "Custom")
    assert table["vswitch_ids"] == ["vsw-1"]
    assert table["routes"][0]["next_hop_type"] == "Instance"
    assert table["routes"][0]["next_hop_id"] == "i-1"


def test_collect_route_tables_requires_configured_account(db):
    with pytest.raises(RuntimeError, match="阿里云未配置"):
        vpc_collector.collect_route_tables()
