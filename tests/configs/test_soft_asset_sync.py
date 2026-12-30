"""软资产归并（T4）的契约测试：GTM → DomainAsset、LTM → LoadBalancerService。

归并拆成两段：configs 侧算候选值（``softasset.build``）、assets 侧落库
（``assets.services.softasset.apply_soft_assets``）。对外仍是一个 ``sync_*`` 入口
（``configs.services.softasset.sync``），事务与并发锁在那里。
"""

import pytest

from assets.models import CIType, ConfigurationItem, Device, DeviceGroup, DeviceGroupMember, DomainAsset, LoadBalancerService, SecurityZone
from assets.services.softasset import apply_soft_assets
from configs.models import ConfigBase, GtmPool, GtmServer, GtmVServer, GtmWideip, LtmPoolMember, LtmVirtualServer
from configs.services.softasset.build import build_domain_drafts, build_lb_drafts, domain_asset_key, lb_asset_key, normalize_fqdn
from configs.services.softasset.sync import sync_domain_assets, sync_load_balancer_services, sync_soft_assets

#: 内外网判定用的设备分组名（运行级配置 NETOPS_EXTERNAL_GTM_GROUP 默认值）
EXTERNAL_GROUP_NAME = "外网GTM"


def _device(hostname: str, device_type: str) -> Device:
    return Device.objects.create(hostname=hostname, device_type=device_type)


def _mark_external(device: Device) -> None:
    """把设备加进「外网GTM」分组：归并时该设备产生的域名判外网。"""
    group, _ = DeviceGroup.objects.get_or_create(name=EXTERNAL_GROUP_NAME, defaults={"group_type": "single"})
    DeviceGroupMember.objects.get_or_create(group=group, device=device, defaults={"device_role": "member"})


def _gtm_wideip(device: Device, name: str, rtype: str = "A", lb_mode: str = "round-robin", ttl: int = 30) -> GtmWideip:
    """一台 GTM 上的一条完整链：wideip → pool → vserver。"""
    server = GtmServer.objects.create(device=device, name="srv1")
    GtmVServer.objects.create(server=server, device=device, name="vs1", ip_address="10.0.0.1", port="80")
    GtmPool.objects.create(device=device, name="pool_web", ttl=ttl, fallback_ip="1.1.1.1", members=[{"server": "srv1", "vserver": "vs1"}])
    return GtmWideip.objects.create(device=device, name=name, rtype=rtype, lb_mode=lb_mode, pools=["pool_web"])


def _ltm_service(device: Device, address: str, port: str, members: int = 3) -> LtmVirtualServer:
    for index in range(members):
        LtmPoolMember.objects.create(device=device, pool_name="pool_web", name=f"node{index}", address=f"192.168.1.{index}", port="8080")
    return LtmVirtualServer.objects.create(
        device=device,
        name="vs_web",
        vs_address=address,
        vs_port=port,
        protocol="tcp",
        status="enabled",
        pool="pool_web",
        profiles=["http"],
        rules=["irule_1"],
    )


def test_normalize_fqdn_strips_dot_and_lowercases():
    assert normalize_fqdn("  A.Example.COM.  ") == "a.example.com"


def test_lb_asset_key_uses_hash_separator():
    assert lb_asset_key("10.1.1.10", "443") == "10.1.1.10#443"
    assert lb_asset_key("2001:db8::1", "80") == "2001:db8::1#80"
    assert lb_asset_key("10.1.1.10", "") == "10.1.1.10"


@pytest.mark.django_db
def test_build_drafts_is_pure_and_carries_no_assets_knowledge():
    """计算段只读：产出 draft，不碰 CI 台账；kind 是字符串而非 CIType 常量

    造 Device 的 fixture 会经登记信号建 CI，所以断言口径是「build 前后 CI 数量不变」，
    而不是「CI 表为空」。
    """
    _gtm_wideip(_device("gtm-a", "gslb"), "A.Example.COM.")
    ci_count_before = ConfigurationItem.objects.count()

    result = build_domain_drafts()

    assert ConfigurationItem.objects.count() == ci_count_before
    assert not DomainAsset.objects.exists()
    draft = result.drafts[0]
    assert (draft.kind, draft.key) == ("domain", "a.example.com#A#internal")
    assert draft.identity == {"fqdn": "a.example.com", "rtype": "A", "scope": "internal"}
    assert draft.values["vips"] == ["10.0.0.1#80"]


@pytest.mark.django_db
def test_apply_drafts_writes_ci_and_extension_row():
    """落库段只写 assets：按 kind 查 CIType，按 key 建 CI 名"""
    _gtm_wideip(_device("gtm-a", "gslb"), "a.example.com")
    drafts = build_domain_drafts().drafts

    stats = apply_soft_assets(drafts)

    assert (stats.created, stats.updated, stats.unchanged) == (1, 0, 0)
    asset = DomainAsset.objects.get()
    assert asset.ci.ci_type == CIType.DOMAIN
    assert asset.ci.name == "a.example.com#A#internal"


@pytest.mark.django_db
def test_wideip_maps_to_domain_asset():
    _gtm_wideip(_device("gtm-a", "gslb"), "A.Example.COM.")

    stats = sync_domain_assets()

    assert (stats.created, stats.updated, stats.skipped) == (1, 0, 0)
    asset = DomainAsset.objects.get()
    assert asset.fqdn == "a.example.com"
    assert asset.rtype == "A"
    assert asset.scope == "internal"
    assert asset.ttl == 30
    assert asset.lb_mode == "round-robin"
    assert asset.pools == ["pool_web"]
    assert asset.fallback_ips == ["1.1.1.1"]
    assert asset.vips == ["10.0.0.1#80"]
    assert asset.devices == ["gtm-a"]
    assert asset.inconsistent is False
    assert asset.ci.ci_type == "domain"


@pytest.mark.django_db
def test_same_fqdn_and_rtype_across_devices_merge_into_one_asset():
    """跨设备同 (fqdn, rtype) 是同一个域名资产：设备多值"""
    _gtm_wideip(_device("gtm-a", "gslb"), "a.example.com", rtype="A")
    _gtm_wideip(_device("gtm-b", "gslb"), "a.example.com", rtype="A")

    sync_domain_assets()

    asset = DomainAsset.objects.get()
    assert asset.rtype == "A"
    assert asset.devices == ["gtm-a", "gtm-b"]
    # 两台设备的成员地址相同 → 去重后仍是一个 VIP#port
    assert asset.vips == ["10.0.0.1#80"]


@pytest.mark.django_db
def test_different_rtypes_split_into_rows():
    """同一 FQDN 不同记录类型拆成多行：归并粒度是 fqdn + rtype + scope"""
    _gtm_wideip(_device("gtm-a", "gslb"), "a.example.com", rtype="A")
    _gtm_wideip(_device("gtm-b", "gslb"), "a.example.com", rtype="AAAA")

    sync_domain_assets()

    assets = DomainAsset.objects.order_by("rtype")
    assert [(asset.rtype, asset.devices) for asset in assets] == [("A", ["gtm-a"]), ("AAAA", ["gtm-b"])]
    assert {asset.ci.name for asset in assets} == {"a.example.com#A#internal", "a.example.com#AAAA#internal"}


@pytest.mark.django_db
def test_external_gtm_group_splits_scope_rows():
    """外网分组设备的域名判外网；同一 fqdn+rtype 内外网各成一行"""
    internal_device = _device("gtm-in", "gslb")
    external_device = _device("gtm-ext", "gslb")
    _mark_external(external_device)
    _gtm_wideip(internal_device, "a.example.com", rtype="A")
    _gtm_wideip(external_device, "a.example.com", rtype="A")

    sync_domain_assets()

    assets = {asset.scope: asset for asset in DomainAsset.objects.all()}
    assert set(assets) == {"internal", "external"}
    assert assets["internal"].devices == ["gtm-in"]
    assert assets["external"].devices == ["gtm-ext"]
    assert assets["external"].ci.name == domain_asset_key("a.example.com", "A", "external")


@pytest.mark.django_db
def test_domain_conflict_marks_inconsistent():
    _gtm_wideip(_device("gtm-a", "gslb"), "a.example.com", lb_mode="round-robin")
    _gtm_wideip(_device("gtm-b", "gslb"), "a.example.com", lb_mode="topology")

    sync_domain_assets()

    asset = DomainAsset.objects.get()
    assert asset.inconsistent is True
    assert asset.conflict_fields == ["lb_mode"]


@pytest.mark.django_db
def test_virtual_server_maps_to_load_balancer_asset():
    _ltm_service(_device("slb-a", "slb"), "10.1.1.10", "443")

    stats = sync_load_balancer_services()

    assert (stats.created, stats.skipped) == (1, 0)
    asset = LoadBalancerService.objects.get()
    assert asset.asset_key == "10.1.1.10#443"
    assert (asset.vip, asset.port, asset.protocol, asset.status) == ("10.1.1.10", "443", "tcp", "enabled")
    assert asset.pools == ["pool_web"]
    assert asset.members == ["192.168.1.0#8080", "192.168.1.1#8080", "192.168.1.2#8080"]
    assert asset.profiles == ["http"]
    assert asset.rules == ["irule_1"]
    assert asset.devices == ["slb-a"]
    assert asset.environment == "prod"
    assert asset.ci.ci_type == "load_balancer_service"


@pytest.mark.django_db
def test_ha_pair_members_are_deduplicated():
    """主备是同一份配置：成员按地址去重，不会因两台设备而重复"""
    _ltm_service(_device("slb-a", "slb"), "10.1.1.10", "443", members=3)
    _ltm_service(_device("slb-b", "slb"), "10.1.1.10", "443", members=3)

    sync_load_balancer_services()

    asset = LoadBalancerService.objects.get()
    assert asset.members == ["192.168.1.0#8080", "192.168.1.1#8080", "192.168.1.2#8080"]
    assert asset.devices == ["slb-a", "slb-b"]


@pytest.mark.django_db
def test_transparent_virtual_server_is_skipped():
    LtmVirtualServer.objects.create(device=_device("slb-a", "slb"), name="vs_transparent", vs_address="", vs_port="80")

    stats = sync_load_balancer_services()

    assert stats.skipped == 1
    assert not LoadBalancerService.objects.exists()


@pytest.mark.django_db
def test_sync_is_idempotent_and_keeps_ci_id():
    _gtm_wideip(_device("gtm-a", "gslb"), "a.example.com")
    _ltm_service(_device("slb-a", "slb"), "10.1.1.10", "443")

    sync_soft_assets()
    domain_ci = DomainAsset.objects.get().ci.ci_id
    service_ci = LoadBalancerService.objects.get().ci.ci_id

    stats = sync_soft_assets()

    assert (stats.created, stats.updated, stats.unchanged) == (0, 0, 2)
    assert DomainAsset.objects.get().ci.ci_id == domain_ci
    assert LoadBalancerService.objects.get().ci.ci_id == service_ci


@pytest.mark.django_db
def test_sync_repairs_ci_name_without_counting_update():
    """CI 名与归并键不一致时修正名称；扩展行值未变不计 updated。"""
    _gtm_wideip(_device("gtm-a", "gslb"), "a.example.com")
    sync_domain_assets()
    asset = DomainAsset.objects.get()
    asset.ci.name = "旧名"
    asset.ci.save(update_fields=["name"])

    stats = sync_domain_assets()

    asset.ci.refresh_from_db()
    assert (stats.created, stats.updated, stats.unchanged) == (0, 0, 1)
    assert asset.ci.name == "a.example.com#A#internal"


@pytest.mark.django_db
def test_sync_updates_changed_config():
    device = _device("gtm-a", "gslb")
    _gtm_wideip(device, "a.example.com", ttl=30)
    sync_domain_assets()

    GtmPool.objects.filter(device=device).update(ttl=60)
    stats = sync_domain_assets()

    assert stats.updated == 1
    assert DomainAsset.objects.get().ttl == 60


@pytest.mark.django_db
def test_merged_assets_are_not_config_products():
    _gtm_wideip(_device("gtm-a", "gslb"), "a.example.com")
    _ltm_service(_device("slb-a", "slb"), "10.1.1.10", "443")
    sync_soft_assets()

    assert DomainAsset not in ConfigBase.__subclasses__()
    assert LoadBalancerService not in ConfigBase.__subclasses__()


@pytest.mark.django_db
def test_lb_drafts_carry_no_ci_type():
    """计算段不 import assets 的 CIType：kind 是普通字符串（Device fixture 会经信号登记
    CI，这里只断言 build 不新增 CI，见 test_build_drafts_is_pure_and_carries_no_assets_knowledge）"""
    _ltm_service(_device("slb-a", "slb"), "10.1.1.10", "443")
    ci_count_before = ConfigurationItem.objects.count()

    result = build_lb_drafts()

    assert result.drafts[0].kind == "lb_service"
    assert result.drafts[0].key == "10.1.1.10#443"
    assert ConfigurationItem.objects.count() == ci_count_before


@pytest.mark.django_db
def test_ltm_service_environment_from_security_zone():
    """设备环境由安全区判定：测试区为 test，其余为 prod。"""
    test_zone = SecurityZone.objects.create(name="测试区")
    prod_zone = SecurityZone.objects.create(name="核心区")
    test_device = Device.objects.create(hostname="slb-test", device_type="slb", security_zone=test_zone)
    prod_device = Device.objects.create(hostname="slb-prod", device_type="slb", security_zone=prod_zone)
    _ltm_service(test_device, "10.9.9.9", "443")
    _ltm_service(prod_device, "10.9.9.10", "443")

    sync_load_balancer_services()

    assert {asset.asset_key: asset.environment for asset in LoadBalancerService.objects.all()} == {
        "10.9.9.9#443": "test",
        "10.9.9.10#443": "prod",
    }


@pytest.mark.django_db
def test_domain_environment_from_security_zone():
    """域名资产环境同样按 WideIP 来源设备的安全区判定。"""
    test_zone = SecurityZone.objects.create(name="测试区")
    test_device = Device.objects.create(hostname="gtm-test", device_type="gslb", security_zone=test_zone)
    _gtm_wideip(test_device, "test.example.com")

    sync_domain_assets()

    assert DomainAsset.objects.get().environment == "test"


@pytest.mark.django_db
def test_mixed_environments_merge_to_production_and_mark_conflict():
    """同一 VIP#port 同时来自测试区与生产设备：归成一条，环境取生产并标注冲突。"""
    test_zone = SecurityZone.objects.create(name="测试区")
    test_device = Device.objects.create(hostname="slb-test", device_type="slb", security_zone=test_zone)
    prod_device = Device.objects.create(hostname="slb-prod", device_type="slb")
    _ltm_service(prod_device, "10.1.1.10", "443")
    _ltm_service(test_device, "10.1.1.10", "443")

    sync_load_balancer_services()

    asset = LoadBalancerService.objects.get()
    assert asset.environment == "prod"
    assert asset.inconsistent is True
    assert "environment" in asset.conflict_fields
