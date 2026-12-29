"""阿里云 SLB 拆分链：入口拆发 / 账号级清单任务落库与续投 / 逐实例、逐组、逐监听详情 / 失败补记录。

采集函数用假实现替换（不触网），落库走真实 apply（configs 侧另有契约测试）。
"""

import logging
from unittest.mock import patch

import pytest

from configs.models import AliyunLbBackendServer, AliyunLbDefaultBackend, AliyunLbListener, AliyunLbRule, AliyunLbServerGroup, AliyunLoadBalancer, AliyunProfile, AliyunProtocol
from core.integrations.errors import IntegrationConnectionError
from core.models import Task
from ingest import tasks as ingest_tasks
from ingest.services import slb_sync

pytestmark = pytest.mark.django_db

INSTANCE = {"load_balancer_id": "lb-1", "load_balancer_name": "prod-slb", "address": "1.2.3.4", "region_id": "cn-hangzhou"}
LISTENER = {"load_balancer_id": "lb-1", "port": "443", "protocol": "HTTPS", "status": "running"}
GROUP = {"server_group_id": "rsp-1", "name": "web-group", "group_type": "vserver"}
BACKEND = {"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100}
DETAIL = {
    "status": "running",
    "backend_port": "8080",
    "server_group_id": "rsp-1",
    "scheduler": "wrr",
    "health_check": {"HealthCheck": "on"},
    "certificate_id": "cert-1",
}


def _cloud_with_accounts():
    """一朵云（prod）两条启用凭证 = 两个资源集账号。"""
    from core.models import IntegrationConfig, IntegrationCredential

    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou")
    IntegrationCredential.objects.create(config=row, name="主账号", resource_set="生产", access_key_id="ak1", access_key_secret="sk1", is_default=True)
    IntegrationCredential.objects.create(config=row, name="子公司", resource_set="测试资源集", access_key_id="ak2", access_key_secret="sk2")


def _patch_collectors(monkeypatch, *, instances=None, listeners=None, groups=None, group_backends=None, instance_backends=None, detail=None, certificates=None, acls=None):
    """把采集器函数换成假实现（任务内是调用时导入，按模块属性替换）。"""
    slb = "ingest.collectors.aliyun.slb"
    monkeypatch.setattr(f"{slb}.collect_instances", lambda account: [INSTANCE] if instances is None else instances)
    monkeypatch.setattr(f"{slb}.collect_listeners", lambda account: [LISTENER] if listeners is None else listeners)
    monkeypatch.setattr(f"{slb}.collect_server_groups", lambda account, lb_id: [GROUP] if groups is None else groups)
    monkeypatch.setattr(f"{slb}.collect_group_backends", lambda account, group_type, group_id: [BACKEND] if group_backends is None else group_backends)
    monkeypatch.setattr(f"{slb}.collect_instance_backends", lambda account, lb_id: [BACKEND] if instance_backends is None else instance_backends)
    monkeypatch.setattr(f"{slb}.collect_listener_detail", lambda account, lb_id, port, protocol: DETAIL if detail is None else detail)
    monkeypatch.setattr(
        f"{slb}.collect_instance_health_rules",
        lambda account, lb_id, listeners: {
            "backend_health": {"i-1:8080": "abnormal"},
            "rules": [{"rule_id": "rule-1", "listener_port": "443", "listener_protocol": "https", "domain": "www.example.com", "url": "/api", "server_group_id": "rsp-1"}],
        },
    )
    monkeypatch.setattr(f"{slb}.collect_certificates", lambda account: [{"profile_id": "cert-1", "name": "wild"}] if certificates is None else certificates)
    monkeypatch.setattr(f"{slb}.collect_acls", lambda account: [{"profile_id": "acl-1", "name": "office"}] if acls is None else acls)


# 入口拆发


def test_entry_dispatches_list_tasks_per_account(monkeypatch):
    _cloud_with_accounts()
    tasks = (
        ingest_tasks.collect_aliyun_slb_instances,
        ingest_tasks.collect_aliyun_slb_certificates,
        ingest_tasks.collect_aliyun_slb_acls,
    )
    with patch.object(tasks[0], "delay") as p1, patch.object(tasks[1], "delay") as p2, patch.object(tasks[2], "delay") as p3:
        result = ingest_tasks.sync_aliyun_slb(None, False)

    # 两账号 × 3 类账号级清单任务 = 6 次投递，入口本身不采集
    assert [call.args[0] for call in p1.call_args_list] == ["prod/主账号", "prod/子公司"]
    for patched in (p1, p2, p3):
        assert patched.call_count == 2
        assert patched.call_args_list[0].args == ("prod/主账号", False)
    assert result["accounts"] == ["prod/主账号", "prod/子公司"] and result["tasks"] == 6


def test_sync_stage_logs_start_and_completion(monkeypatch, caplog):
    _cloud_with_accounts()
    _patch_collectors(monkeypatch)
    with caplog.at_level(logging.INFO, logger="netops.observability"):
        slb_sync.sync_instances("prod/主账号")

    messages = [row.getMessage() for row in caplog.records if row.name == "netops.observability"]
    assert messages[0] == "阿里云 SLB 实例清单 开始: account=prod/主账号"
    assert messages[1].startswith("阿里云 SLB 实例清单 完成: account=prod/主账号 ok=1 failed=0 instances=1 elapsed=")


def test_entry_account_filter_targets_single_account(monkeypatch):
    _cloud_with_accounts()
    with patch.object(ingest_tasks.collect_aliyun_slb_instances, "delay") as instances_delay, patch.object(ingest_tasks.collect_aliyun_slb_certificates, "delay"):
        ingest_tasks.sync_aliyun_slb("prod/子公司", False)

    instances_delay.assert_called_once_with("prod/子公司", False)


def test_entry_without_accounts_records_failure(caplog):
    """没有可用账号：外部连接缺失只记一行 ERROR、落失败 Task，不向 Celery 上抛 traceback。"""
    with caplog.at_level(logging.ERROR, logger="ingest.tasks.aliyun_slb"):
        result = ingest_tasks.sync_aliyun_slb(None, False)

    assert result["status"] == "failed"
    assert "没有可用账号" in result["error"]
    assert Task.objects.filter(task_type="aliyun_slb_sync", status="failed").exists()
    errors = [row for row in caplog.records if "阿里云 SLB 拆发失败" in row.getMessage()]
    assert len(errors) == 1 and errors[0].exc_info is None


# 账号级清单任务


def test_instances_task_applies_and_dispatches_followups(monkeypatch):
    _cloud_with_accounts()
    _patch_collectors(monkeypatch)
    with (
        patch.object(ingest_tasks.collect_aliyun_slb_listeners, "delay") as listeners_delay,
        patch.object(ingest_tasks.collect_aliyun_slb_server_groups, "delay") as groups_delay,
        patch.object(ingest_tasks.collect_aliyun_slb_instance_backends, "delay") as backends_delay,
        patch.object(ingest_tasks.collect_aliyun_slb_instance_health_rules, "delay") as health_delay,
    ):
        result = ingest_tasks.collect_aliyun_slb_instances("prod/主账号", False)

    assert result["instances"] == 1
    assert AliyunLoadBalancer.objects.filter(account="prod/主账号", load_balancer_id="lb-1").exists()
    # 监听清单一次拉全；服务器组 / 默认后端 / 健康与规则逐实例投递
    listeners_delay.assert_called_once_with("prod/主账号", False)
    groups_delay.assert_called_once_with("prod/主账号", "lb-1")
    backends_delay.assert_called_once_with("prod/主账号", "lb-1")
    health_delay.assert_called_once_with("prod/主账号", "lb-1")


def test_instances_task_prunes_within_account_scope(monkeypatch):
    _cloud_with_accounts()
    AliyunLoadBalancer.objects.create(account="prod/主账号", load_balancer_id="lb-old", region_id="cn-hangzhou")
    AliyunLoadBalancer.objects.create(account="prod/主账号", load_balancer_id="lb-other-region", region_id="cn-shanghai")
    AliyunLoadBalancer.objects.create(account="prod/子公司", load_balancer_id="lb-other")
    _patch_collectors(monkeypatch, instances=[INSTANCE])
    with (
        patch.object(ingest_tasks.collect_aliyun_slb_listeners, "delay"),
        patch.object(ingest_tasks.collect_aliyun_slb_server_groups, "delay"),
        patch.object(ingest_tasks.collect_aliyun_slb_instance_backends, "delay"),
        patch.object(ingest_tasks.collect_aliyun_slb_instance_health_rules, "delay"),
    ):
        ingest_tasks.collect_aliyun_slb_instances("prod/主账号", True)

    # prune 只删本账号、本轮地域下未出现的实例；其它地域与别账号资源不动
    assert not AliyunLoadBalancer.objects.filter(load_balancer_id="lb-old").exists()
    assert AliyunLoadBalancer.objects.filter(load_balancer_id="lb-other").exists()


def test_instances_task_failure_records_failed_task(monkeypatch):
    _cloud_with_accounts()

    def boom(account):
        raise RuntimeError("云不可达")

    monkeypatch.setattr("ingest.collectors.aliyun.slb.collect_instances", boom)
    with pytest.raises(RuntimeError, match="云不可达"):
        ingest_tasks.collect_aliyun_slb_instances("prod/主账号", False)

    assert Task.objects.filter(task_type="aliyun_slb_instances", status="failed").exists()


def test_instances_task_integration_failure_logs_without_traceback(monkeypatch, caplog):
    """外部连接失败只记一行 ERROR 并落失败 Task，不向 Celery 上抛 traceback。"""
    _cloud_with_accounts()

    def boom(account):
        raise IntegrationConnectionError("云不可达")

    monkeypatch.setattr("ingest.collectors.aliyun.slb.collect_instances", boom)
    with caplog.at_level(logging.ERROR, logger="ingest.tasks.aliyun_slb"):
        result = ingest_tasks.collect_aliyun_slb_instances("prod/主账号", False)

    assert result["status"] == "failed" and "云不可达" in result["error"]
    assert Task.objects.filter(task_type="aliyun_slb_instances", status="failed").exists()
    errors = [row for row in caplog.records if "实例列表采集失败" in row.getMessage()]
    assert len(errors) == 1 and errors[0].exc_info is None


def test_listeners_task_stores_rows_and_dispatches_listener_detail(monkeypatch):
    _cloud_with_accounts()
    AliyunLoadBalancer.objects.create(account="prod/主账号", load_balancer_id="lb-1")
    _patch_collectors(monkeypatch)
    with patch.object(ingest_tasks.collect_aliyun_slb_listener_detail, "delay") as listener_delay:
        result = ingest_tasks.collect_aliyun_slb_listeners("prod/主账号", False)

    assert result == {"account": "prod/主账号", "stored": 1, "skipped": 0}
    assert AliyunLbListener.objects.filter(load_balancer__load_balancer_id="lb-1", port="443", protocol="HTTPS").exists()
    listener_delay.assert_called_once_with("prod/主账号", "lb-1", "443", "HTTPS")


def test_listeners_task_skips_listeners_without_instance_row(monkeypatch):
    _cloud_with_accounts()
    _patch_collectors(monkeypatch, instances=[])  # 实例行还没落（并发）
    with patch.object(ingest_tasks.collect_aliyun_slb_listener_detail, "delay") as listener_delay:
        result = ingest_tasks.collect_aliyun_slb_listeners("prod/主账号", False)

    # 实例行不存在 → 跳过并计数，不投详情
    assert result == {"account": "prod/主账号", "stored": 0, "skipped": 1}
    listener_delay.assert_not_called()


# 逐实例 / 逐组 / 逐监听详情任务


def test_server_groups_task_stores_groups_and_dispatches_group_detail(monkeypatch):
    _cloud_with_accounts()
    AliyunLoadBalancer.objects.create(account="prod/主账号", load_balancer_id="lb-1")
    _patch_collectors(monkeypatch)
    with patch.object(ingest_tasks.collect_aliyun_slb_group_detail, "delay") as group_delay:
        result = ingest_tasks.collect_aliyun_slb_server_groups("prod/主账号", "lb-1")

    assert result["server_groups"] == 1
    group = AliyunLbServerGroup.objects.get(load_balancer__load_balancer_id="lb-1", server_group_id="rsp-1")
    assert (group.name, group.group_type) == ("web-group", "vserver")
    group_delay.assert_called_once_with("prod/主账号", "lb-1", "rsp-1", "vserver")


def test_server_groups_task_failure_records_failed_task(monkeypatch):
    _cloud_with_accounts()

    def boom(account, lb_id):
        raise RuntimeError("组接口不可用")

    monkeypatch.setattr("ingest.collectors.aliyun.slb.collect_server_groups", boom)
    with pytest.raises(RuntimeError, match="组接口不可用"):
        ingest_tasks.collect_aliyun_slb_server_groups("prod/主账号", "lb-1")

    assert Task.objects.filter(task_type="aliyun_slb_server_groups", status="failed").exists()


def test_group_detail_task_writes_backends(monkeypatch):
    _cloud_with_accounts()
    lb = AliyunLoadBalancer.objects.create(account="prod/主账号", load_balancer_id="lb-1")
    AliyunLbServerGroup.objects.create(load_balancer=lb, server_group_id="rsp-1", name="web-group")
    _patch_collectors(monkeypatch)

    result = ingest_tasks.collect_aliyun_slb_group_detail("prod/主账号", "lb-1", "rsp-1", "vserver")

    assert result["backends"] == 1
    backend = AliyunLbServerGroup.objects.get(server_group_id="rsp-1").backends.get()
    assert (backend.server_id, backend.port, backend.is_backup) == ("i-1", "8080", False)


def test_group_detail_task_failure_records_failed_task(monkeypatch):
    _cloud_with_accounts()

    def boom(account, group_type, group_id):
        raise RuntimeError("组属性不可用")

    monkeypatch.setattr("ingest.collectors.aliyun.slb.collect_group_backends", boom)
    with pytest.raises(RuntimeError, match="组属性不可用"):
        ingest_tasks.collect_aliyun_slb_group_detail("prod/主账号", "lb-1", "rsp-1", "vserver")

    assert Task.objects.filter(task_type="aliyun_slb_group_detail", status="failed").exists()


def test_instance_backends_task_writes_default_backends(monkeypatch):
    _cloud_with_accounts()
    AliyunLoadBalancer.objects.create(account="prod/主账号", load_balancer_id="lb-1")
    _patch_collectors(monkeypatch)

    result = ingest_tasks.collect_aliyun_slb_instance_backends("prod/主账号", "lb-1")

    assert result["default_backends"] == 1
    backend = AliyunLbDefaultBackend.objects.get(load_balancer__load_balancer_id="lb-1")
    assert (backend.server_id, backend.port) == ("i-1", "8080")


def test_instance_backends_task_failure_records_failed_task(monkeypatch):
    _cloud_with_accounts()

    def boom(account, lb_id):
        raise RuntimeError("实例属性不可用")

    monkeypatch.setattr("ingest.collectors.aliyun.slb.collect_instance_backends", boom)
    with pytest.raises(RuntimeError, match="实例属性不可用"):
        ingest_tasks.collect_aliyun_slb_instance_backends("prod/主账号", "lb-1")

    assert Task.objects.filter(task_type="aliyun_slb_instance_backends", status="failed").exists()


def test_listener_detail_task_updates_listener_and_protocol(monkeypatch):
    _cloud_with_accounts()
    lb = AliyunLoadBalancer.objects.create(account="prod/主账号", load_balancer_id="lb-1")
    AliyunLbListener.objects.create(load_balancer=lb, port="443", protocol="HTTPS")
    _patch_collectors(monkeypatch)

    result = ingest_tasks.collect_aliyun_slb_listener_detail("prod/主账号", "lb-1", "443", "HTTPS")

    assert result["applied"] is True
    listener = AliyunLbListener.objects.get(load_balancer__load_balancer_id="lb-1", port="443", protocol="HTTPS")
    assert (listener.backend_port, listener.server_group_id) == ("8080", "rsp-1")
    protocol = AliyunProtocol.objects.get(listener=listener)
    assert (protocol.scheduler, protocol.certificate_id, protocol.health_check) == ("wrr", "cert-1", {"HealthCheck": "on"})


def test_listener_detail_task_skips_when_listener_missing(monkeypatch):
    _cloud_with_accounts()
    _patch_collectors(monkeypatch)

    result = ingest_tasks.collect_aliyun_slb_listener_detail("prod/主账号", "lb-1", "443", "HTTPS")

    assert result["applied"] is False


# 修饰对象清单任务


def test_profile_task_applies_with_account_scope(monkeypatch):
    _cloud_with_accounts()
    _patch_collectors(monkeypatch)

    result = ingest_tasks.collect_aliyun_slb_certificates("prod/主账号", False)

    assert result["certificates"] == 1
    profile = AliyunProfile.objects.get(account="prod/主账号", profile_id="cert-1")
    assert profile.profile_type == "server_certificate"


def test_profile_task_prunes_within_account_and_type(monkeypatch):
    _cloud_with_accounts()
    AliyunProfile.objects.create(account="prod/主账号", profile_id="cert-stale", profile_type="server_certificate")
    AliyunProfile.objects.create(account="prod/主账号", profile_id="acl-keep", profile_type="acl")
    _patch_collectors(monkeypatch)

    ingest_tasks.collect_aliyun_slb_certificates("prod/主账号", True)

    assert not AliyunProfile.objects.filter(profile_id="cert-stale").exists()
    assert AliyunProfile.objects.filter(profile_id="acl-keep").exists()


# 全链同步（命令 --sync / --dry-run 共用）


def test_full_chain_sync_writes_all_layers(monkeypatch):
    _cloud_with_accounts()
    _patch_collectors(monkeypatch)

    result = slb_sync.run_sync(account="prod/主账号", prune=False)

    assert result["instances"] == 1 and result["listeners"] == 1
    assert result["server_groups"] == 1 and result["backends"] == 1 and result["default_backends"] == 1
    assert AliyunLoadBalancer.objects.filter(account="prod/主账号").count() == 1
    assert AliyunProfile.objects.filter(account="prod/主账号").count() == 2
    listener = AliyunLbListener.objects.get(load_balancer__load_balancer_id="lb-1", port="443", protocol="HTTPS")
    assert AliyunProtocol.objects.filter(listener=listener, scheduler="wrr").exists()
    assert AliyunLbDefaultBackend.objects.filter(load_balancer__load_balancer_id="lb-1").exists()
    # 运行态：健康状态更新到后端行、规则先删后建
    assert AliyunLbBackendServer.objects.get(server_id="i-1").health_status == "abnormal"
    assert AliyunLbRule.objects.get(rule_id="rule-1").server_group_id == "rsp-1"


def test_full_chain_dry_run_rolls_back(monkeypatch):
    _cloud_with_accounts()
    _patch_collectors(monkeypatch)

    result = slb_sync.run_sync(account="prod/主账号", dry_run=True)

    assert result["dry_run"] is True and result["instances"] == 1
    assert not AliyunLoadBalancer.objects.exists()
    assert not AliyunProfile.objects.exists()


def test_instances_carry_account_resource_set_and_environment(monkeypatch):
    """实例落库带上账号资源集与按资源集判定的环境。"""
    _cloud_with_accounts()
    _patch_collectors(monkeypatch)

    slb_sync.sync_instances("prod/主账号")
    slb_sync.sync_instances("prod/子公司")

    prod = AliyunLoadBalancer.objects.get(account="prod/主账号")
    test = AliyunLoadBalancer.objects.get(account="prod/子公司")
    assert (prod.resource_set, prod.environment) == ("生产", "prod")
    assert (test.resource_set, test.environment) == ("测试资源集", "test")
