"""资产接入信息（AssetAccess）的模型约束、地址解析与导入映射。"""

import pytest
from django.db import IntegrityError, transaction
from openpyxl import Workbook

from assets.models import AccessCommand, AssetAccess, CIType, ConfigurationItem, Device, DeviceGroup, DeviceGroupMember
from assets.services.access import (
    bulk_primary_addresses,
    ensure_ci_for_device,
    get_enabled_access,
    primary_address,
    with_management_address,
)
from configs.config_owner import resolve_config_owner
from ingest.device_import import _import_devices

DEVICES_URL = "/api/assets/devices/"


def _device(hostname: str, **kwargs) -> Device:
    return Device.objects.create(hostname=hostname, device_type="switch", **kwargs)


def _access(device: Device, access_type: str = "ssh", purpose: str = "default", **kwargs) -> AssetAccess:
    return AssetAccess.objects.create(ci=ensure_ci_for_device(device), access_type=access_type, purpose=purpose, **kwargs)


@pytest.mark.django_db
def test_port_defaults_by_access_type():
    device = _device("ACC-SW01")

    ssh = AssetAccess.objects.create(ci=ensure_ci_for_device(device), access_type="ssh", address="10.0.0.1")
    snmp = AssetAccess.objects.create(ci=ssh.ci, access_type="snmp", address="10.0.0.1")
    ipmi = AssetAccess.objects.create(ci=ssh.ci, access_type="ipmi", address="10.0.0.2")

    assert ssh.port == 22
    assert snmp.port == 161
    assert ipmi.port == 623


@pytest.mark.django_db
def test_ci_type_guard_and_uniqueness():
    ci = ConfigurationItem.objects.create(ci_type=CIType.APPLICATION_SERVICE, name="svc")
    with pytest.raises(ValueError, match="不支持 ci_type"):
        AssetAccess.objects.create(ci=ci, access_type="http", address="10.0.0.1")

    device = _device("ACC-SW02")
    _access(device, "ssh", "default", address="10.0.0.3")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            _access(device, "ssh", "default", address="10.0.0.4")


@pytest.mark.django_db
def test_primary_address_priority_and_bulk_annotation():
    device = _device("ACC-SW03")
    _access(device, "snmp", "default", address="10.0.0.30")
    _access(device, "ipmi", "default", address="10.0.0.31")
    assert primary_address(device) == "10.0.0.30"

    _access(device, "ssh", "default", address="10.0.0.29")
    assert primary_address(device) == "10.0.0.29"
    assert bulk_primary_addresses([device]) == {device.pk: "10.0.0.29"}
    assert with_management_address(Device.objects.filter(pk=device.pk)).get().management_address == "10.0.0.29"


@pytest.mark.django_db
def test_stack_backup_uses_owner_access():
    master = _device("ACC-STACK-A")
    backup = _device("ACC-STACK-B")
    group = DeviceGroup.objects.create(name="ACC-STACK", group_type="stack")
    DeviceGroupMember.objects.create(group=group, device=master, device_role="master")
    DeviceGroupMember.objects.create(group=group, device=backup, device_role="backup")
    _access(master, "ssh", "default", address="10.0.0.40")

    assert resolve_config_owner(backup) == master
    assert get_enabled_access(resolve_config_owner(backup), "ssh").address == "10.0.0.40"
    assert primary_address(backup) == ""


@pytest.mark.django_db
def test_device_api_exposes_management_address_but_not_credentials(api_client):
    device = _device("ACC-API01")
    _access(device, "ssh", "default", address="10.0.0.50", auth_type="password", username="admin", password="secret")

    res = api_client.get(DEVICES_URL, {"search": "10.0.0.50"})

    assert res.status_code == 200
    assert res.data["count"] == 1
    row = res.data["results"][0]
    assert row["management_address"] == "10.0.0.50"
    assert "password" not in row
    assert "username" not in row


@pytest.mark.django_db
def test_access_commands_store_grouped_commands():
    device = _device("ACC-CMD01")
    access = _access(device, "ssh", "default", address="10.0.0.70")
    AccessCommand.objects.create(access=access, name="接口检查", commands=["display interface brief", "display interface description"], sort_order=1)
    AccessCommand.objects.create(access=access, name="版本信息", commands=["display version"])

    assert list(access.commands.values_list("name", flat=True)) == ["版本信息", "接口检查"]
    assert access.commands.get(name="接口检查").commands == ["display interface brief", "display interface description"]

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AccessCommand.objects.create(access=access, name="接口检查", commands=["display version"])


@pytest.mark.django_db
def test_device_import_maps_ip_and_credentials():
    wb = Workbook()
    ws = wb.active
    ws.append(["主机名", "IP", "类型", "厂商", "型号", "数据中心", "机房", "机柜", "安全区", "U位", "高度", "备注", "账号类型", "用户名", "密码", "Enable密码", "端口", "超时"])
    ws.append(["ACC-IMP01", "10.0.0.60", "switch", "H3C", "", "", "", "", "", "", "", "", "admin", "admin", "secret", "enable123", "", ""])

    result = _import_devices(ws)

    assert result["errors"] == []
    device = Device.objects.get(hostname="ACC-IMP01")
    default = AssetAccess.objects.get(ci__object_link__source_id=device.pk, access_type="ssh", purpose="default")
    assert default.address == "10.0.0.60"
    assert default.auth_type == "none"

    admin = AssetAccess.objects.get(ci=default.ci, access_type="ssh", purpose="admin")
    assert admin.username == "admin"
    assert admin.password == "secret"
    assert admin.enable_password == "enable123"
    assert admin.driver == "h3c_comware"
    assert admin.options == {"connection_type": "napalm"}
