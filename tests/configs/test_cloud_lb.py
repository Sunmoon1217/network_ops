"""云平台 SLB 配置行：分层落库、幂等、主备组、默认后端、软资产归并。

采集器只在有云凭据的环境跑，这里直接喂「采集产出的 dict」驱动落库，按同步链的分层顺序
（实例行 → 监听清单 → 组清单 → 组后端 → 默认后端 → 协议参数）覆盖各 ``apply_*`` 的形状。
"""

import pytest

from assets.models import LoadBalancerService
from configs.models import AliyunLbBackendServer, AliyunLbDefaultBackend, AliyunLbListener, AliyunLbRule, AliyunLbServerGroup, AliyunLoadBalancer, AliyunProfile, AliyunProtocol
from configs.services.cloud_lb import (
    apply_aliyun_group_backends,
    apply_aliyun_instance_backends,
    apply_aliyun_instance_health_rules,
    apply_aliyun_instances,
    apply_aliyun_listener_detail,
    apply_aliyun_listeners,
    apply_aliyun_profiles,
    apply_aliyun_server_groups,
)
from configs.services.softasset.build import build_lb_drafts
from configs.services.softasset.sync import sync_soft_assets

ACCOUNT = "prod/主账号"

INSTANCE = {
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
}

LISTENER = {
    "load_balancer_id": "lb-xxxx",
    "port": "443",
    "protocol": "HTTPS",
    "status": "running",
    "backend_port": "8080",
    "server_group_id": "rsp-1",
    "description": "web",
}

LISTENER_DETAIL = {
    "status": "running",
    "backend_port": "8080",
    "server_group_id": "rsp-1",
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
}

GROUPS = [
    {"server_group_id": "rsp-1", "name": "web-group", "group_type": "vserver"},
    {"server_group_id": "rsp-ms-1", "name": "ha-group", "group_type": "master_slave"},
]

GROUP_BACKENDS = {
    "rsp-1": [
        {"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100, "server_type": "ecs", "is_backup": False},
        {"server_id": "i-2", "address": "10.0.0.2", "port": "8080", "weight": 50, "server_type": "ecs", "is_backup": False},
    ],
    "rsp-ms-1": [
        {"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100, "server_type": "ecs", "is_backup": False},
        {"server_id": "i-3", "address": "10.0.0.3", "port": "8080", "weight": 100, "server_type": "ecs", "is_backup": True},
    ],
}

CERTIFICATES = [{"profile_id": "cert-1", "name": "wildcard", "payload": {"fingerprint": "aa:bb", "domain": "*.example.com"}}]
ACLS = [{"profile_id": "acl-1", "name": "white-list", "payload": {"address_ip_version": "ipv4", "entries": ["1.1.1.1/32"]}}]


def _seed(**instance_overrides):
    """按同步链分层顺序落一套最小数据（1 个 HTTPS 监听 + 普通/主备组 + 默认后端 + 证书/ACL）。"""
    overrides = dict(INSTANCE)
    overrides.update(instance_overrides)
    load_balancer_id = overrides["load_balancer_id"]
    apply_aliyun_instances([overrides], account=ACCOUNT)
    apply_aliyun_listeners([{**LISTENER, "load_balancer_id": load_balancer_id}], account=ACCOUNT)
    apply_aliyun_server_groups(load_balancer_id, GROUPS)
    for group_id, backends in GROUP_BACKENDS.items():
        apply_aliyun_group_backends(group_id, backends)
    apply_aliyun_instance_backends(load_balancer_id, [{"server_id": "i-9", "address": "10.0.0.9", "port": "9090", "weight": 50}])
    apply_aliyun_profiles(CERTIFICATES, account=ACCOUNT, profile_type="server_certificate")
    apply_aliyun_profiles(ACLS, account=ACCOUNT, profile_type="acl")
    apply_aliyun_listener_detail(load_balancer_id, "443", "HTTPS", LISTENER_DETAIL)


@pytest.mark.django_db
def test_instance_listeners_groups_and_backends_are_saved():
    _seed()

    stats = apply_aliyun_instances([INSTANCE], account=ACCOUNT)
    assert (stats.created, stats.updated, stats.deleted) == (0, 1, 0)

    lb = AliyunLoadBalancer.objects.get()
    assert (lb.account, lb.load_balancer_id, lb.address, lb.region_id) == (ACCOUNT, "lb-xxxx", "1.2.3.4", "cn-hangzhou")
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

    default_backend = AliyunLbDefaultBackend.objects.get()
    assert (default_backend.server_id, default_backend.port) == ("i-9", "9090")


@pytest.mark.django_db
def test_sync_is_idempotent():
    _seed()
    _seed()

    assert AliyunLoadBalancer.objects.count() == 1
    assert AliyunLbListener.objects.count() == 1
    assert AliyunLbServerGroup.objects.count() == 2
    # 先删后建：组行 pk 会变，但后端数与内容稳定
    assert AliyunLbBackendServer.objects.count() == 4
    assert AliyunLbDefaultBackend.objects.count() == 1
    # 协议参数 1:1，不随重复同步翻倍
    assert AliyunProtocol.objects.count() == 1


@pytest.mark.django_db
def test_children_are_replaced_when_listener_removed():
    _seed()

    apply_aliyun_listeners([{**LISTENER, "load_balancer_id": "lb-xxxx", "port": "80", "protocol": "TCP"}], account=ACCOUNT)

    assert AliyunLbListener.objects.count() == 1
    assert not AliyunProtocol.objects.exists()


@pytest.mark.django_db
def test_prune_deletes_instances_absent_from_batch():
    _seed()
    # 服务器组 ID 在阿里云侧全局唯一：另一台实例用另一组 ID
    apply_aliyun_instances([{**INSTANCE, "load_balancer_id": "lb-new", "address": "5.6.7.8"}], account=ACCOUNT)
    apply_aliyun_server_groups("lb-new", [{"server_group_id": "rsp-new", "name": "new-group", "group_type": "vserver"}])
    apply_aliyun_group_backends("rsp-new", [{"server_id": "i-9", "address": "10.0.0.9", "port": "80", "weight": 100}])

    stats = apply_aliyun_instances([{**INSTANCE, "load_balancer_id": "lb-new", "address": "5.6.7.8"}], account=ACCOUNT, prune=True)

    assert stats.deleted == 1
    assert list(AliyunLoadBalancer.objects.values_list("load_balancer_id", flat=True)) == ["lb-new"]
    # 级联删除带走了旧实例的子表
    assert AliyunLbListener.objects.count() == 0
    assert AliyunLbServerGroup.objects.count() == 1
    assert AliyunLbBackendServer.objects.count() == 1


@pytest.mark.django_db
def test_prune_with_empty_batch_keeps_rows():
    """全部采集失败（空批）不等于「云上没有实例」，不能整车清空。"""
    _seed()

    stats = apply_aliyun_instances([], account=ACCOUNT, prune=True)

    assert stats.deleted == 0
    assert AliyunLoadBalancer.objects.count() == 1


@pytest.mark.django_db
def test_cloud_listener_merges_into_load_balancer_asset():
    _seed()

    result = build_lb_drafts()

    assert len(result.drafts) == 1
    draft = result.drafts[0]
    assert (draft.kind, draft.key) == ("lb_service", "1.2.3.4#443")
    assert draft.values["vip"] == "1.2.3.4"
    assert draft.values["protocol"] == "HTTPS"
    # 关联组名进 pools（与本地 pool 同列），后端地址进 members
    assert draft.values["pools"] == ["web-group"]
    assert draft.values["members"] == ["10.0.0.1#8080", "10.0.0.2#8080"]
    assert draft.values["cloud_instances"] == ["lb-xxxx"]
    assert draft.values["devices"] == []
    assert draft.values["environment"] == "prod"


@pytest.mark.django_db
def test_cloud_asset_is_written_by_soft_asset_sync():
    _seed()
    stats = sync_soft_assets("lb")

    assert stats.created == 1
    asset = LoadBalancerService.objects.get()
    assert (asset.asset_key, asset.vip, asset.port) == ("1.2.3.4#443", "1.2.3.4", "443")
    assert asset.cloud_instances == ["lb-xxxx"]
    assert asset.members == ["10.0.0.1#8080", "10.0.0.2#8080"]
    assert asset.devices == []


@pytest.mark.django_db
def test_listener_without_instance_address_is_skipped():
    _seed(address="")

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
    _seed()

    sync_soft_assets("lb")

    asset = LoadBalancerService.objects.get()
    assert asset.devices == ["slb-a"]
    assert asset.cloud_instances == ["lb-xxxx"]
    assert asset.pools == ["pool_web", "web-group"]
    # 成员并集去重：本地该 VS 未挂成员，只剩云侧两个后端
    assert asset.members == ["10.0.0.1#8080", "10.0.0.2#8080"]


@pytest.mark.django_db
def test_profiles_are_account_scoped_and_upserted():
    """修饰对象按 (account, profile_id) 去重：同账号重复采集只更新一行，不重复建。"""
    _seed()
    _seed()

    assert AliyunProfile.objects.count() == 2
    by_type = {profile.profile_type: profile for profile in AliyunProfile.objects.all()}
    assert by_type["acl"].payload["entries"] == ["1.1.1.1/32"]
    assert by_type["server_certificate"].payload["domain"] == "*.example.com"
    # 账号级清单：都带来源账号、不挂实例
    assert all(profile.account == ACCOUNT for profile in by_type.values())


@pytest.mark.django_db
def test_health_rules_update_backends_and_rebuild_rules():
    """健康状态是运行态：按「后端标识:后端端口」更新已有后端行；规则先删后建，删除即消失。"""
    _seed()
    health = {"i-1:8080": "abnormal", "10.0.0.2:8080": "normal", "i-9:9090": "normal"}
    rules = [
        {"rule_id": "rule-1", "rule_name": "api", "listener_port": "443", "listener_protocol": "https", "domain": "www.example.com", "url": "/api", "server_group_id": "rsp-1"}
    ]

    stats = apply_aliyun_instance_health_rules("lb-xxxx", health, rules)

    assert stats == {"health_matched": 3, "rules": 1}
    assert {(b.server_group.server_group_id, b.server_id): b.health_status for b in AliyunLbBackendServer.objects.all()} == {
        ("rsp-1", "i-1"): "abnormal",
        ("rsp-1", "i-2"): "normal",
        ("rsp-ms-1", "i-1"): "abnormal",
        ("rsp-ms-1", "i-3"): "",
    }
    rule = AliyunLbRule.objects.get()
    assert (rule.rule_id, rule.domain, rule.url, rule.server_group_id) == ("rule-1", "www.example.com", "/api", "rsp-1")
    assert (rule.listener_port, rule.listener_protocol) == ("443", "https")

    # 规则被云上删掉：先删后建，不能留上一轮的残留行
    stats = apply_aliyun_instance_health_rules("lb-xxxx", {}, [])
    assert stats == {"health_matched": 0, "rules": 0}
    assert not AliyunLbRule.objects.exists()


@pytest.mark.django_db
def test_health_rules_before_backends_are_dropped_and_retried():
    """运行态任务先于逐组任务到：后端行还不存在，健康记录丢弃（下轮补齐），规则仍落库。"""
    apply_aliyun_instances([INSTANCE], account=ACCOUNT)

    stats = apply_aliyun_instance_health_rules(
        "lb-xxxx",
        {"i-1:8080": "abnormal"},
        [{"rule_id": "rule-1", "listener_port": "443", "listener_protocol": "https", "domain": "a.com", "url": "/", "server_group_id": "rsp-1"}],
    )

    assert stats == {"health_matched": 0, "rules": 1}
    assert AliyunLbBackendServer.objects.count() == 0
    assert AliyunLbRule.objects.get().rule_id == "rule-1"


@pytest.mark.django_db
def test_instance_carries_resource_set_and_environment():
    apply_aliyun_instances([INSTANCE], account=ACCOUNT, resource_set="测试资源集", environment="test")

    lb = AliyunLoadBalancer.objects.get()
    assert (lb.resource_set, lb.environment) == ("测试资源集", "test")


@pytest.mark.django_db
def test_cloud_listener_environment_comes_from_instance():
    _seed()
    AliyunLoadBalancer.objects.update(environment="test")

    draft = build_lb_drafts().drafts[0]

    assert draft.values["environment"] == "test"
