"""实物资产位置二态（上架 ⇄ 存储）的契约测试。

上架状态由 ``cabinet`` 是否为空派生，不落状态字段：已上架展示机柜链
（数据中心 / 机房 / 机柜 / U 位），未上架展示 ``storage_location``。
覆盖 Device 与 PhysicalServer 两个实物资产载体，以及 API 的 ``?racked=`` 过滤。
"""

import pytest

from assets.models import Cabinet, CIType, ConfigurationItem, DataCenter, Device, PhysicalServer, Room

PHY_URL = "/api/assets/physical-servers/"
DEV_URL = "/api/assets/devices/"


def _cabinet(name: str = "A-01") -> Cabinet:
    dc = DataCenter.objects.create(name=f"DC-{name}")
    room = Room.objects.create(name="机房一", datacenter=dc)
    return Cabinet.objects.create(name=name, room=room)


def _physical_server(name: str, **kwargs) -> PhysicalServer:
    ci = ConfigurationItem.objects.create(ci_type=CIType.PHYSICAL_SERVER, name=name)
    return PhysicalServer.objects.create(ci=ci, hostname=name, **kwargs)


@pytest.mark.django_db
def test_physical_server_location_display_both_states():
    """未上架显示存储位置，上架后显示机柜链 + U 位；下架（清机柜）回落存储位置。"""
    server = _physical_server("srv-01", storage_location="库房A/货架3")
    assert server.racked is False
    assert server.location_display == "库房A/货架3"

    server.cabinet = _cabinet()
    server.u_position = 12
    assert server.racked is True
    assert server.location_display == f"{server.cabinet} U12"
    # 机柜链完整：数据中心 / 机房 / 机柜编号
    assert "DC-A-01" in server.location_display and "机房一" in server.location_display

    server.cabinet = None
    server.u_position = None
    assert server.location_display == "库房A/货架3"


@pytest.mark.django_db
def test_physical_server_location_display_blank_when_unset():
    """未上架且没填存储位置给空串（未录入），不算错误。"""
    server = _physical_server("srv-02")
    assert server.location_display == ""


@pytest.mark.django_db
def test_device_location_display_prefers_cabinet_chain():
    """设备同口径：有机柜走机柜链（不掺 storage_location），无机柜走存储位置。"""
    device = Device.objects.create(hostname="sw-01", device_type="switch", storage_location="库房B")
    assert device.racked is False
    assert device.location_display == "库房B"

    device.cabinet = _cabinet("B-02")
    device.u_position = 5
    assert device.racked is True
    assert device.location_display == f"{device.cabinet} U5"


@pytest.mark.django_db
def test_physical_server_cabinet_can_be_deleted_without_cascade():
    """机柜删除不连带删物理机台账（SET_NULL），位置回落到存储位置。"""
    cabinet = _cabinet()
    server = _physical_server("srv-03", cabinet=cabinet, u_position=3, storage_location="库房C")
    cabinet.delete()
    server.refresh_from_db()
    assert server.cabinet is None and server.racked is False
    assert server.location_display == "库房C"


@pytest.mark.django_db
def test_api_racked_filter_and_display_fields(api_client):
    """列表带 racked / location_display；?racked=true|false 按 cabinet 是否为空过滤。"""
    _physical_server("srv-racked", cabinet=_cabinet(), u_position=2)
    _physical_server("srv-stored", storage_location="库房A")

    payload = api_client.get(PHY_URL).json()
    assert payload["count"] == 2

    racked_row = next(row for row in payload["results"] if row["hostname"] == "srv-racked")
    assert racked_row["racked"] is True
    assert "A-01" in racked_row["location_display"]
    stored_row = next(row for row in payload["results"] if row["hostname"] == "srv-stored")
    assert stored_row["racked"] is False
    assert stored_row["location_display"] == "库房A"

    assert api_client.get(PHY_URL, {"racked": "true"}).json()["count"] == 1
    assert api_client.get(PHY_URL, {"racked": "false"}).json()["count"] == 1
    assert api_client.get(PHY_URL, {"racked": "nope"}).json()["count"] == 2


@pytest.mark.django_db
def test_api_device_racked_filter(api_client):
    """设备的 ?racked= 过滤与 PhysicalServer 同口径。"""
    Device.objects.create(hostname="sw-racked", device_type="switch", cabinet=_cabinet(), u_position=1)
    Device.objects.create(hostname="sw-stored", device_type="switch", storage_location="库房B")

    assert api_client.get(DEV_URL, {"racked": "true"}).json()["count"] == 1
    assert api_client.get(DEV_URL, {"racked": "false"}).json()["count"] == 1
