"""统一配置项体系（T1）的契约测试。

现阶段 API 只读，录入走配置解析 / Excel 导入：ci_id 稳定锚点、类型匹配、扩展一对一
在模型层保证；API 侧覆盖分页 / 搜索 / 过滤与只读契约，以及 CI 台账不被
``purge_configs`` 误清。
"""

import pytest
from django.db import IntegrityError, transaction

from assets.models import (
    ASSET_KIND_PHYSICAL,
    ASSET_KIND_SOFT,
    CI_TYPE_CHOICES,
    PHYSICAL_TYPES,
    SOFT_TYPES,
    CIObjectLink,
    CIType,
    ConfigurationItem,
    DatabaseInstance,
    Device,
    PhysicalServer,
    VirtualMachine,
)
from configs.models import ConfigBase

CI_URL = "/api/assets/configuration-items/"
PHY_URL = "/api/assets/physical-servers/"


def _ci(ci_type: str, name: str) -> ConfigurationItem:
    return ConfigurationItem.objects.create(ci_type=ci_type, name=name)


@pytest.mark.django_db
def test_ci_id_generated_on_create_and_stable():
    """ci_id 是 T15 纳管锚点：改名 / 二次 save 都不能让它变"""
    ci = _ci(CIType.PHYSICAL_SERVER, "host-01")

    assert ci.ci_id.startswith("CI-")
    assert len(ci.ci_id) == len("CI-") + 12
    original = ci.ci_id
    ci.name = "host-renamed"
    ci.save()
    ci.refresh_from_db()
    assert ci.ci_id == original


@pytest.mark.django_db
def test_ci_id_is_unique():
    other = _ci(CIType.VIRTUAL_MACHINE, "vm-01")
    with pytest.raises(IntegrityError), transaction.atomic():
        ConfigurationItem.objects.create(ci_id=other.ci_id, ci_type=CIType.VIRTUAL_MACHINE, name="vm-02")


@pytest.mark.django_db
def test_ci_is_not_configbase_subclass():
    """purge_configs 按 ConfigBase.__subclasses__() 枚举；CI 台账不能被配置清理带走"""
    assert ConfigurationItem not in ConfigBase.__subclasses__()
    assert PhysicalServer not in ConfigBase.__subclasses__()


@pytest.mark.django_db
def test_extension_requires_matching_ci_type():
    ci = _ci(CIType.VIRTUAL_MACHINE, "vm-01")
    with pytest.raises(ValueError, match="ci_type"):
        PhysicalServer.objects.create(ci=ci, hostname="wrong")


@pytest.mark.django_db
def test_extension_is_one_to_one_with_ci():
    ci = _ci(CIType.PHYSICAL_SERVER, "host-01")
    PhysicalServer.objects.create(ci=ci, hostname="host-01")
    with pytest.raises(IntegrityError), transaction.atomic():
        PhysicalServer.objects.create(ci=ci, hostname="dup")


@pytest.mark.django_db
def test_api_list_search_filter_and_pagination(api_client):
    for index in range(3):
        _ci(CIType.PHYSICAL_SERVER, f"host-{index}")
    _ci(CIType.VIRTUAL_MACHINE, "vm-alpha")

    payload = api_client.get(CI_URL).json()
    assert payload["count"] == 4
    assert all(row["ci_id"].startswith("CI-") for row in payload["results"])

    by_type = api_client.get(CI_URL, {"ci_type": CIType.PHYSICAL_SERVER}).json()
    assert by_type["count"] == 3

    by_search = api_client.get(CI_URL, {"search": "vm-alpha"}).json()
    assert by_search["count"] == 1
    assert by_search["results"][0]["name"] == "vm-alpha"

    page = api_client.get(CI_URL, {"page_size": 2}).json()
    assert page["count"] == 4
    assert len(page["results"]) == 2


@pytest.mark.django_db
def test_ci_id_is_server_sided_and_api_is_read_only(operator_client):
    """ci_id 由服务端（模型）生成、monitor_status 是 T15 预留字段；API 只读，
    客户端没有任何写入口可以指定它们。"""
    ci = _ci(CIType.APPLICATION_SERVICE, "svc-01")
    assert ci.ci_id.startswith("CI-") and ci.monitor_status == ""

    res = operator_client.post(
        CI_URL,
        {
            "ci_id": "CI-FORGED",
            "ci_type": CIType.APPLICATION_SERVICE,
            "name": "svc-02",
            "monitor_status": "down",
        },
        format="json",
    )
    assert res.status_code == 405, res.content
    assert ConfigurationItem.objects.count() == 1


@pytest.mark.django_db
def test_physical_server_api_is_read_only(operator_client):
    """扩展表也不接受 API 写入；一对一与类型匹配由模型层保证。"""
    ci = _ci(CIType.PHYSICAL_SERVER, "host-01")
    res = operator_client.post(PHY_URL, {"ci": ci.pk, "hostname": "host-01", "cpu_cores": 32}, format="json")
    assert res.status_code == 405, res.content
    assert not PhysicalServer.objects.exists()


@pytest.mark.django_db
def test_mismatched_ci_type_rejected_by_model(operator_client):
    """API 只读（POST 405）；类型不匹配在模型层拦住，返回 ValueError 而不是 500。"""
    ci = _ci(CIType.VIRTUAL_MACHINE, "vm-01")
    res = operator_client.post(PHY_URL, {"ci": ci.pk, "hostname": "wrong"}, format="json")
    assert res.status_code == 405
    with pytest.raises(ValueError, match="ci_type"):
        PhysicalServer.objects.create(ci=ci, hostname="wrong")


def test_ci_type_only_registers_assets():
    """CIType 只登记资产（实物 2 + 软资产 7），不混入设备内部功能 / 配置项模型名。

    判据：软资产的身份来自自身全局标识，设备只是部署位置之一；Vlan / Vrf /
    Interface / Route / ArpMac 的身份是 (设备, 名称)，强依赖所属设备，不算资产。
    """
    values = {value for value, _label in CI_TYPE_CHOICES}
    assert values == PHYSICAL_TYPES | SOFT_TYPES
    assert not PHYSICAL_TYPES & SOFT_TYPES
    assert PHYSICAL_TYPES == {CIType.DEVICE, CIType.PHYSICAL_SERVER}
    assert SOFT_TYPES == {
        CIType.VIRTUAL_MACHINE,
        CIType.DATABASE_INSTANCE,
        CIType.APPLICATION_SERVICE,
        CIType.SUBNET,
        CIType.IP_ADDRESS,
        CIType.DOMAIN,
        CIType.LOAD_BALANCER_SERVICE,
    }


def test_config_model_names_are_not_ci_types():
    """配置模型名不能当 CI 类型：域名 / LB 是归并后的软资产，不是配置行"""
    values = {value for value, _label in CI_TYPE_CHOICES}
    forbidden = {
        "vlan",
        "vrf",
        "interface",
        "route",
        "arp_mac",
        "gtm_wideip",
        "ltm_virtual_server",
        "ltm_pool",
        "gtm_pool",
        "policy",
        "nat_rule",
        "device_config",
        "device_group",
    }
    assert not values & forbidden
    # 域名 / 负载均衡服务用资产名，不用配置模型名
    assert CIType.DOMAIN == "domain"
    assert CIType.LOAD_BALANCER_SERVICE == "load_balancer_service"


@pytest.mark.django_db
def test_kind_attrs_follow_asset_kind():
    """save() 按 KIND_ATTRS 落 asset_kind 并清空对侧属性：硬资产带 owner、软资产带 applicant。"""
    phy = _ci(CIType.PHYSICAL_SERVER, "host-kind")
    phy.owner = "张三"
    phy.applicant = "李四"  # 写入对侧属性
    phy.save()
    phy.refresh_from_db()
    assert phy.asset_kind == ASSET_KIND_PHYSICAL
    assert phy.owner == "张三"
    assert phy.applicant == ""  # 对侧被模型清空

    soft = _ci(CIType.VIRTUAL_MACHINE, "vm-kind")
    soft.applicant = "李四"
    soft.owner = "王五"
    soft.save()
    soft.refresh_from_db()
    assert soft.asset_kind == ASSET_KIND_SOFT
    assert soft.applicant == "李四"
    assert soft.owner == ""


@pytest.mark.django_db
def test_ci_type_name_unique():
    """全资产唯一兜底：同类型同名重复登记被唯一约束拦住。"""
    _ci(CIType.APPLICATION_SERVICE, "svc-dup")
    with pytest.raises(IntegrityError), transaction.atomic():
        _ci(CIType.APPLICATION_SERVICE, "svc-dup")


@pytest.mark.django_db
def test_api_kind_and_kind_attrs_filters(api_client):
    """?kind= / ?owner= / ?applicant= 走主表列过滤；序列化器带大类属性字段。"""
    phy = _ci(CIType.PHYSICAL_SERVER, "host-f")
    phy.owner = "张三"
    phy.save()
    soft = _ci(CIType.VIRTUAL_MACHINE, "vm-f")
    soft.applicant = "李四"
    soft.save()

    payload = api_client.get(CI_URL).json()
    phy_row = next(row for row in payload["results"] if row["name"] == "host-f")
    soft_row = next(row for row in payload["results"] if row["name"] == "vm-f")
    assert phy_row["asset_kind"] == ASSET_KIND_PHYSICAL and phy_row["owner"] == "张三"
    assert soft_row["asset_kind"] == ASSET_KIND_SOFT and soft_row["applicant"] == "李四"

    assert api_client.get(CI_URL, {"kind": ASSET_KIND_PHYSICAL}).json()["count"] == 1
    assert api_client.get(CI_URL, {"kind": ASSET_KIND_SOFT}).json()["count"] == 1
    assert api_client.get(CI_URL, {"kind": "nope"}).json()["count"] == 0
    assert api_client.get(CI_URL, {"owner": "张三"}).json()["count"] == 1
    assert api_client.get(CI_URL, {"applicant": "李四"}).json()["count"] == 1


@pytest.mark.django_db
def test_device_save_registers_ci_automatically():
    """Device.save() 信号兜底：任何入口建设备都自动登记 CI（含 admin），改名同步。"""
    device = Device.objects.create(hostname="sw-signal", device_type="switch")
    link = CIObjectLink.objects.filter(source_type=CIType.DEVICE, source_id=device.pk).select_related("ci").first()
    assert link is not None
    assert link.ci.name == "sw-signal"
    assert link.ci.asset_kind == ASSET_KIND_PHYSICAL

    device.hostname = "sw-signal-renamed"
    device.save()
    link.refresh_from_db()
    assert link.ci.name == "sw-signal-renamed"
    # ci_id 是稳定锚点，改名不动它


@pytest.mark.django_db
def test_soft_asset_natural_keys_unique():
    """VM hostname 唯一、DB (host_name, port) 组合唯一；port 为 NULL 的行不参与唯一。"""
    vm_ci = _ci(CIType.VIRTUAL_MACHINE, "vm-a")
    VirtualMachine.objects.create(ci=vm_ci, hostname="vm-host")
    another = _ci(CIType.VIRTUAL_MACHINE, "vm-b")
    with pytest.raises(IntegrityError), transaction.atomic():
        VirtualMachine.objects.create(ci=another, hostname="vm-host")

    db_ci = _ci(CIType.DATABASE_INSTANCE, "db-a")
    DatabaseInstance.objects.create(ci=db_ci, host_name="db-host", port=3306)
    other_db = _ci(CIType.DATABASE_INSTANCE, "db-b")
    with pytest.raises(IntegrityError), transaction.atomic():
        DatabaseInstance.objects.create(ci=other_db, host_name="db-host", port=3306)
    # port 为 NULL 不撞唯一键
    DatabaseInstance.objects.create(ci=other_db, host_name="db-host", port=None)
