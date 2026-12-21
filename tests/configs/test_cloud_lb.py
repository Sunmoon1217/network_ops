"""云平台 SLB 配置行：落库、幂等、主备组、软资产归并。

采集器只在有云凭据的环境跑，这里直接喂「采集产出的 dict」驱动落库，覆盖分步入口
（``apply_aliyun_lb_inventory`` / ``apply_aliyun_slb_detail`` / ``apply_aliyun_profiles``）
与兼容入口 ``apply_aliyun_slb`` 的全部形状（普通组 / 主备组 / 监听冗余组名 / prune）。
"""

import pytest

from assets.models import LoadBalancerService
from configs.models import AliyunLbBackendServer, AliyunLbListener, AliyunLbRule, AliyunLbServerGroup, AliyunLoadBalancer, AliyunProfile, AliyunProtocol
from configs.services.cloud_lb import apply_aliyun_lb_inventory, apply_aliyun_profiles, apply_aliyun_slb, apply_aliyun_slb_detail
from configs.services.softasset.build import build_lb_drafts
from configs.services.softasset.sync import sync_soft_assets


def _instance(**overrides) -> dict:
    """一个最小实例：1 个 HTTPS 监听 + 1 个普通组 + 1 个主备组。"""
    instance = {
        "load_balancer_id": "lb-xxxx",
        "load_balancer_name": "prod-slb",
        "load_balancer_status": "active",
        "business_status": "Normal",
        "spec_type": "slb.s2.small",
        "address_type": "internet",
        "region_id": "cn-hangzhou",
        "vpc_id": "vpc-1",
        "vswitch_id": "vsw-1",
        "network_type": "vpc",
        "address": "1.2.3.4",
        "address_ip_version": "ipv4",
        "internet_charge_type": "paybytraffic",
        "bandwidth": 100,
        "resource_group_id": "rg-1",
        "createtime": "2026-01-02T03:04:05Z",
        "listeners": [
            {
                "port": "443",
                "protocol": "HTTPS",
                "status": "running",
                "backend_port": "8080",
                "scheduler": "wrr",
                "health_check": {"HealthCheck": "on", "HealthCheckType": "http"},
                "sticky_session": "on",
                "sticky_session_type": "insert",
                "cookie_timeout": 1800,
                "idle_timeout": 15,
                "gzip": "on",
                "tls_cipher_policy_id": "tls-1",
                "certificate_id": "cert-1",
                "acl_id": "acl-1",
                "acl_type": "white",
                "acl_status": "on",
                "server_group_id": "rsp-1",
                "description": "web",
            }
        ],
        "server_groups": [
            {
                "server_group_id": "rsp-1",
                "name": "web-group",
                "group_type": "vserver",
                "backends": [
                    {"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100, "server_type": "ecs", "is_backup": False},
                    {"server_id": "i-2", "address": "10.0.0.2", "port": "8080", "weight": 50, "server_type": "ecs", "is_backup": False},
                ],
            },
            {
                "server_group_id": "rsp-ms-1",
                "name": "ha-group",
                "group_type": "master_slave",
                "backends": [
                    {"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100, "server_type": "ecs", "is_backup": False},
                    {"server_id": "i-3", "address": "10.0.0.3", "port": "8080", "weight": 100, "server_type": "ecs", "is_backup": True},
                ],
            },
        ],
        # 后端健康状态：按「后端ID:端口」匹配；i-2 那条云侧只给 IP，走地址兜底
        "backend_health": {"i-1:8080": "abnormal", "10.0.0.2:8080": "normal"},
        # 转发规则：域名 / 路径分流到虚拟服务器组，端口与协议来自发起查询的那个监听
        "rules": [
            {
                "rule_id": "rule-1",
                "rule_name": "web-rule",
                "listener_port": "443",
                "listener_protocol": "https",
                "domain": "www.example.com",
                "url": "/api",
                "server_group_id": "rsp-1",
            },
        ],
        "profiles": [
            {
                "profile_id": "acl-1",
                "name": "white-list",
                "profile_type": "acl",
                "payload": {"address_ip_version": "ipv4", "entries": ["1.1.1.1/32"]},
            },
            {
                "profile_id": "cert-1",
                "name": "wildcard",
                "profile_type": "server_certificate",
                "payload": {"fingerprint": "aa:bb", "domain": "*.example.com"},
            },
        ],
    }
    instance.update(overrides)
    return instance


@pytest.mark.django_db
def test_instance_listeners_groups_and_backends_are_saved():
    stats = apply_aliyun_slb([_instance()])

    assert (stats.created, stats.updated, stats.deleted) == (1, 0, 0)
    lb = AliyunLoadBalancer.objects.get()
    assert (lb.load_balancer_id, lb.address, lb.region_id) == ("lb-xxxx", "1.2.3.4", "cn-hangzhou")
    assert lb.createtime is not None

    listener = AliyunLbListener.objects.get()
    assert (listener.port, listener.protocol, listener.backend_port) == ("443", "HTTPS", "8080")
    # 关联组名是冗余快照：列表页不必逐行查组表
    assert (listener.server_group_id, listener.server_group_name) == ("rsp-1", "web-group")

    # 协议参数在 1:1 的 AliyunProtocol 上，监听只留身份
    protocol = AliyunProtocol.objects.get(listener=listener)
    assert protocol.scheduler == "wrr"
    assert protocol.health_check["HealthCheck"] == "on"
    assert protocol.sticky_session == "on"
    assert (protocol.tls_cipher_policy_id, protocol.certificate_id) == ("tls-1", "cert-1")
    assert (protocol.acl_id, protocol.acl_type, protocol.acl_status) == ("acl-1", "white", "on")

    assert AliyunLbServerGroup.objects.count() == 2
    assert set(AliyunLbServerGroup.objects.values_list("group_type", flat=True)) == {"vserver", "master_slave"}

    backends = AliyunLbBackendServer.objects.filter(server_group__server_group_id="rsp-ms-1")
    assert {b.server_id: b.is_backup for b in backends} == {"i-1": False, "i-3": True}

    # 健康状态是运行态快照：匹配得上才写，没探到的留空（空不等于「不健康」）
    assert {(b.server_group.server_group_id, b.server_id): b.health_status for b in AliyunLbBackendServer.objects.all()} == {
        ("rsp-1", "i-1"): "abnormal",
        ("rsp-1", "i-2"): "normal",
        ("rsp-ms-1", "i-1"): "abnormal",
        ("rsp-ms-1", "i-3"): "",
    }

    # 转发规则归属实例，目标只存组 ID：组名由前端用组清单关联，组改名不会把规则行带脏
    rule = AliyunLbRule.objects.get()
    assert (rule.rule_id, rule.domain, rule.url, rule.server_group_id) == ("rule-1", "www.example.com", "/api", "rsp-1")
    assert (rule.listener_port, rule.listener_protocol) == ("443", "https")


@pytest.mark.django_db
def test_sync_is_idempotent():
    apply_aliyun_slb([_instance()])
    stats = apply_aliyun_slb([_instance()])

    assert (stats.created, stats.updated, stats.deleted) == (0, 1, 0)
    assert AliyunLbListener.objects.count() == 1
    assert AliyunLbServerGroup.objects.count() == 2
    # 先删后建：组行 pk 会变，但后端数与内容稳定
    assert AliyunLbBackendServer.objects.count() == 4
    # 协议参数 1:1，不随重复同步翻倍
    assert AliyunProtocol.objects.count() == 1
    assert AliyunLbRule.objects.count() == 1


@pytest.mark.django_db
def test_children_are_replaced_when_listener_removed():
    apply_aliyun_slb([_instance()])

    apply_aliyun_slb([_instance(listeners=[])])

    assert not AliyunLbListener.objects.exists()


@pytest.mark.django_db
def test_rules_are_cleared_when_instance_loses_them():
    """规则被删掉时要跟着消失：先删后建，不能留下上一轮的残留行。"""
    apply_aliyun_slb([_instance()])
    apply_aliyun_slb([_instance(rules=[])])

    assert not AliyunLbRule.objects.exists()


@pytest.mark.django_db
def test_prune_deletes_instances_absent_from_batch():
    apply_aliyun_slb([_instance()])
    # 服务器组 ID 在阿里云侧全局唯一：另一台实例用另一组 ID
    other = _instance(
        load_balancer_id="lb-new",
        server_groups=[
            {
                "server_group_id": "rsp-new",
                "name": "new-group",
                "group_type": "vserver",
                "backends": [{"server_id": "i-9", "address": "10.0.0.9", "port": "80", "weight": 100, "server_type": "ecs", "is_backup": False}],
            }
        ],
        listeners=[{"port": "80", "protocol": "TCP", "server_group_id": "rsp-new"}],
        rules=[],
    )

    stats = apply_aliyun_slb([other], prune=True)

    assert stats.deleted == 1
    assert list(AliyunLoadBalancer.objects.values_list("load_balancer_id", flat=True)) == ["lb-new"]
    # 级联删除带走了旧实例的子表
    assert AliyunLbListener.objects.count() == 1
    assert AliyunLbServerGroup.objects.count() == 1
    assert not AliyunLbRule.objects.exists()
    assert AliyunLbBackendServer.objects.count() == 1


@pytest.mark.django_db
def test_prune_with_empty_batch_keeps_rows():
    """全部采集失败（空批）不等于「云上没有实例」，不能整车清空。"""
    apply_aliyun_slb([_instance()])

    stats = apply_aliyun_slb([], prune=True)

    assert stats.deleted == 0
    assert AliyunLoadBalancer.objects.count() == 1


@pytest.mark.django_db
def test_cloud_listener_merges_into_load_balancer_asset():
    apply_aliyun_slb([_instance()])

    result = build_lb_drafts()

    assert len(result.drafts) == 1
    draft = result.drafts[0]
    assert (draft.kind, draft.key) == ("lb_service", "1.2.3.4#443")
    assert draft.values["vip"] == "1.2.3.4"
    assert draft.values["protocol"] == "HTTPS"
    # 关联组名进 pools（与本地 pool 同列），后端数进 member_count
    assert draft.values["pools"] == ["web-group"]
    assert draft.values["member_count"] == 2
    assert draft.values["cloud_instances"] == ["lb-xxxx"]
    assert draft.values["devices"] == []


@pytest.mark.django_db
def test_cloud_asset_is_written_by_soft_asset_sync():
    apply_aliyun_slb([_instance()])
    stats = sync_soft_assets("lb")

    assert stats.created == 1
    asset = LoadBalancerService.objects.get()
    assert (asset.asset_key, asset.vip, asset.port) == ("1.2.3.4#443", "1.2.3.4", "443")
    assert asset.cloud_instances == ["lb-xxxx"]
    assert asset.devices == []


@pytest.mark.django_db
def test_listener_without_instance_address_is_skipped():
    apply_aliyun_slb([_instance(address="")])

    result = build_lb_drafts()

    assert result.drafts == []
    assert result.skipped == 1


@pytest.mark.django_db
def test_local_and_cloud_same_vip_merge_into_one_asset():
    """本地 F5 与云 SLB 上同一个 VIP#port 是同一个服务资产：设备与云实例各记各的。"""
    from assets.models import Device
    from configs.models import LtmVirtualServer

    device = Device.objects.create(hostname="slb-a", device_type="slb")
    LtmVirtualServer.objects.create(device=device, name="vs_web", vs_address="1.2.3.4", vs_port="443", protocol="https", status="enabled", pool="pool_web")
    apply_aliyun_slb([_instance()])

    sync_soft_assets("lb")

    asset = LoadBalancerService.objects.get()
    assert asset.devices == ["slb-a"]
    assert asset.cloud_instances == ["lb-xxxx"]
    assert asset.pools == ["pool_web", "web-group"]
    # 两侧成员数取最大值而不是相加（主备 / 同服务不重复计数）
    assert asset.member_count == 2


@pytest.mark.django_db
def test_profiles_are_saved_and_reused_across_instances():
    """修饰对象按 profile_id 复用：两台实例引用同一个 ACL 只落一行。"""
    other = _instance(
        load_balancer_id="lb-yyyy",
        address="5.6.7.8",
        server_groups=[
            {"server_group_id": "rsp-2", "name": "web-2", "group_type": "vserver", "backends": []},
        ],
        listeners=[{"port": "443", "protocol": "HTTPS", "server_group_id": "rsp-2"}],
        # 规则 ID 与服务器组 ID 一样在阿里云侧全局唯一：另一台实例用另一条规则
        rules=[{"rule_id": "rule-9", "rule_name": "y-rule", "listener_port": "443", "listener_protocol": "https", "server_group_id": "rsp-2"}],
    )

    apply_aliyun_slb([_instance(), other])

    assert AliyunProfile.objects.count() == 2
    by_type = {profile.profile_type: profile for profile in AliyunProfile.objects.all()}
    assert by_type["acl"].name == "white-list"
    assert by_type["acl"].payload["entries"] == ["1.1.1.1/32"]
    assert by_type["server_certificate"].payload["domain"] == "*.example.com"


# ── 分步入口：清单层 / 详情层 / 账号级修饰对象 ────────────────────────


def _inventory_instance(**overrides) -> dict:
    """清单层的实例行：``collect_load_balancers`` 的产出，不含监听与子结构。"""
    instance = {key: value for key, value in _instance().items() if key not in {"listeners", "server_groups", "backend_health", "rules", "profiles"}}
    instance.update(overrides)
    return instance


def _inventory_listener(load_balancer_id: str = "lb-xxxx", **overrides) -> dict:
    """清单层的监听行：``collect_listeners`` 的产出（拿不到关联组与协议参数）。"""
    listener = {key: value for key, value in _instance()["listeners"][0].items() if key in {"port", "protocol", "status", "backend_port", "description"}}
    listener.update(load_balancer_id=load_balancer_id, **overrides)
    return listener


def _detail(**overrides) -> dict:
    """详情层的单实例详情：``collect_instance_detail`` 的产出。"""
    detail = {key: value for key, value in _instance().items() if key in {"listeners", "server_groups", "backend_health", "rules"}}
    detail.update(overrides)
    return detail


def _profiles() -> list[dict]:
    return _instance()["profiles"]


@pytest.mark.django_db
def test_inventory_writes_instances_and_listener_identity_only():
    stats = apply_aliyun_lb_inventory([_inventory_instance()], [_inventory_listener()])

    assert (stats.created, stats.updated, stats.deleted) == (1, 0, 0)
    lb = AliyunLoadBalancer.objects.get()
    assert (lb.load_balancer_id, lb.address) == ("lb-xxxx", "1.2.3.4")

    listener = AliyunLbListener.objects.get()
    assert (listener.port, listener.protocol, listener.status, listener.backend_port) == ("443", "HTTPS", "running", "8080")
    # 关联组与协议参数属详情层：清单层拿不到 VServerGroupId，留空等详情补
    assert (listener.server_group_id, listener.server_group_name) == ("", "")
    assert not AliyunProtocol.objects.exists()
    assert not AliyunLbServerGroup.objects.exists()


@pytest.mark.django_db
def test_inventory_is_idempotent_and_rebuilds_listener_rows():
    apply_aliyun_lb_inventory([_inventory_instance()], [_inventory_listener()])
    stats = apply_aliyun_lb_inventory([_inventory_instance()], [_inventory_listener(status="stopped")])

    assert (stats.created, stats.updated, stats.deleted) == (0, 1, 0)
    assert AliyunLbListener.objects.count() == 1
    assert AliyunLbListener.objects.get().status == "stopped"


@pytest.mark.django_db
def test_inventory_drops_listeners_without_a_matching_instance():
    """监听按实例归组：本轮实例清单里没有的监听无处可挂，直接丢弃。"""
    apply_aliyun_lb_inventory([_inventory_instance()], [_inventory_listener(load_balancer_id="lb-ghost")])

    assert AliyunLoadBalancer.objects.count() == 1
    assert not AliyunLbListener.objects.exists()


@pytest.mark.django_db
def test_detail_fills_protocol_group_and_rules():
    apply_aliyun_lb_inventory([_inventory_instance()], [_inventory_listener()])

    apply_aliyun_slb_detail("lb-xxxx", _detail())

    listener = AliyunLbListener.objects.get()
    assert (listener.server_group_id, listener.server_group_name) == ("rsp-1", "web-group")
    assert AliyunProtocol.objects.get().scheduler == "wrr"
    assert AliyunLbServerGroup.objects.count() == 2
    assert AliyunLbRule.objects.get().rule_id == "rule-1"
    assert AliyunLbBackendServer.objects.filter(health_status="abnormal").count() == 2


@pytest.mark.django_db
def test_detail_skips_unknown_instance():
    """实例行不存在就跳过：详情任务不该把被 prune 掉的实例又写回来。"""
    apply_aliyun_slb_detail("lb-ghost", _detail())

    assert not AliyunLoadBalancer.objects.exists()
    assert not AliyunLbServerGroup.objects.exists()


@pytest.mark.django_db
def test_detail_keeps_protocol_rows_when_attributes_block_failed():
    """监听属性整块没采到（空列表）不该清掉上一轮的协议参数与关联组名。"""
    apply_aliyun_lb_inventory([_inventory_instance()], [_inventory_listener()])
    apply_aliyun_slb_detail("lb-xxxx", _detail())

    apply_aliyun_slb_detail("lb-xxxx", _detail(listeners=[], server_groups=[], rules=[]))

    assert AliyunProtocol.objects.count() == 1
    assert AliyunLbListener.objects.get().server_group_name == "web-group"
    # 服务器组与规则是「本轮确实拿到了清单」才重建的，空清单就是真的没有了
    assert not AliyunLbServerGroup.objects.exists()
    assert not AliyunLbRule.objects.exists()


@pytest.mark.django_db
def test_detail_never_prunes_instances():
    """只有清单层看得到本账号的完整实例集合：详情落库不动别的实例行。"""
    apply_aliyun_lb_inventory([_inventory_instance(), _inventory_instance(load_balancer_id="lb-other", address="9.9.9.9")])

    apply_aliyun_slb_detail("lb-xxxx", _detail())

    assert sorted(AliyunLoadBalancer.objects.values_list("load_balancer_id", flat=True)) == ["lb-other", "lb-xxxx"]


@pytest.mark.django_db
def test_profiles_are_account_level_and_idempotent():
    """ACL / 证书是账号级资源：不挂实例，重复同步只更新不翻倍。"""
    stats = apply_aliyun_profiles(_profiles())

    assert (stats.created, stats.updated, stats.deleted) == (2, 0, 0)
    assert {profile.load_balancer_id for profile in AliyunProfile.objects.all()} == {None}

    stats = apply_aliyun_profiles(_profiles())
    assert (stats.created, stats.updated, stats.deleted) == (0, 2, 0)
    assert AliyunProfile.objects.count() == 2


@pytest.mark.django_db
def test_profiles_survive_instance_deletion():
    """实例被 prune 掉不该带走共享的 ACL / 证书：FK 留空正是为了这个。"""
    apply_aliyun_lb_inventory([_inventory_instance()])
    apply_aliyun_profiles(_profiles())

    apply_aliyun_lb_inventory([_inventory_instance(load_balancer_id="lb-new", address="9.9.9.9")], prune=True)

    assert list(AliyunLoadBalancer.objects.values_list("load_balancer_id", flat=True)) == ["lb-new"]
    assert AliyunProfile.objects.count() == 2


@pytest.mark.django_db
def test_profiles_prune_only_covers_types_in_batch():
    """prune 只清「本轮覆盖到的类型里、本轮没出现的」：只同步 ACL 不该带走证书。"""
    apply_aliyun_profiles(_profiles())

    stats = apply_aliyun_profiles([{"profile_id": "acl-2", "name": "new-list", "profile_type": "acl", "payload": {}}], prune=True)

    assert (stats.created, stats.updated, stats.deleted) == (1, 0, 1)
    assert set(AliyunProfile.objects.values_list("profile_id", flat=True)) == {"cert-1", "acl-2"}


@pytest.mark.django_db
def test_profiles_prune_with_empty_batch_keeps_rows():
    apply_aliyun_profiles(_profiles())

    stats = apply_aliyun_profiles([], prune=True)

    assert stats.deleted == 0
    assert AliyunProfile.objects.count() == 2
