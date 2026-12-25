"""访问流重建任务（analysis.run_access_flow_rebuild_stage）：worker 内直接写库契约。

守护：

- 任务名/类型/路由与 acks_late 范围；
- 设备锁被占走 retry；开关关闭跳过；
- 按 configs 当前签名与 AccessFlowPolicy.signature 基线 diff：未变跳过、变化策略重写、
  删除策略清理命中与快照；写库后 stage/task 收尾；
- 线程池按策略并发（多策略结果都写入）。
"""

from contextlib import contextmanager

import pytest
from celery.exceptions import Retry
from django.conf import settings

from analysis.models import AccessFlow, AccessFlowHit, AccessFlowPolicy
from analysis.tasks import DeviceBusyWaitError, rebuild_access_flows
from assets.models import Device
from configs.models import AddressBook, Policy, Service
from configs.signature import sync_policy_signatures
from core import tasktypes
from core.config import SETTING_DEFAULTS
from core.models import Stage, Task
from ingest.tasks import run_collection_stage, run_config_parse_stage


def test_task_name_matches_settings_and_routes():
    """任务名三处对账 + 类型注册：改名/改 key 必须同步。"""
    assert settings.ACCESS_FLOW_TASK == "analysis.run_access_flow_rebuild_stage"
    assert rebuild_access_flows.name == settings.ACCESS_FLOW_TASK
    assert settings.CELERY_TASK_ROUTES[settings.ACCESS_FLOW_TASK] == {"queue": "access_flow"}
    assert tasktypes.first_stage_of(settings.ACCESS_FLOW_TASK_TYPE) == settings.ACCESS_FLOW_TASK_TYPE
    assert tasktypes.handler_for(settings.ACCESS_FLOW_TASK_TYPE) is rebuild_access_flows


def test_acks_late_is_scoped_to_rebuild_task_only():
    """acks_late 是任务级的：只给重建任务开，既有任务与全局配置保持原样"""
    assert rebuild_access_flows.acks_late is True
    assert rebuild_access_flows.reject_on_worker_lost is True
    assert not run_collection_stage.acks_late, "既有任务不该被顺手改成 acks_late"
    assert not run_config_parse_stage.acks_late
    assert getattr(settings, "CELERY_TASK_ACKS_LATE", None) is None, "不许用全局设置代替任务级"


@pytest.fixture(autouse=True)
def enable_access_flow_dispatch(monkeypatch):
    """本文件直接跑任务：打开总开关（conftest 默认关掉以防测试真投递）。"""
    from core import config

    real_get_bool = config.get_bool

    def _get_bool(key: str) -> bool:
        if key == "ACCESS_FLOW_DISPATCH":
            return True
        return real_get_bool(key)

    monkeypatch.setattr(config, "get_bool", _get_bool)


@pytest.fixture(autouse=True)
def free_device_lock(monkeypatch):
    """默认不碰真实 Redis：设备锁一律放行。"""

    @contextmanager
    def _free(_device_id, timeout=600):
        yield True

    monkeypatch.setattr("analysis.flow_runtime.device_lock", _free)


@pytest.fixture
def stage_factory(db):
    """建一条「访问流重建」任务及其唯一阶段。"""

    def _make(target_id=1, target_type="device", params=None):
        task = Task.objects.create(
            task_type=settings.ACCESS_FLOW_TASK_TYPE,
            target_type=target_type,
            target_id=target_id,
            target_label="_t_af_task",
            params=params or {},
        )
        return Stage.objects.create(task=task, stage_type=settings.ACCESS_FLOW_TASK_TYPE)

    return _make


def _device(hostname: str) -> Device:
    return Device.objects.create(hostname=hostname, device_type="firewall")


def _policy(device: Device, policy_id: str, *, src_ip: str = "10.0.0.1", dst_ip: str = "10.0.0.2", port: str = "80", order: int = 0) -> Policy:
    src = AddressBook.objects.create(device=device, name=f"src-{src_ip}", address_type="subnet", ip_start=src_ip, ip_end=src_ip, ip_netmask="32")
    dst = AddressBook.objects.create(device=device, name=f"dst-{dst_ip}", address_type="subnet", ip_start=dst_ip, ip_end=dst_ip, ip_netmask="32")
    svc = Service.objects.create(device=device, name=f"svc-{port}-{order}", protocol="tcp", port=port)
    policy = Policy.objects.create(device=device, policy_id=policy_id, order=order, name=f"p-{policy_id}", action="allow")
    policy.source_addresses.set([src])
    policy.destination_addresses.set([dst])
    policy.services.set([svc])
    return policy


@pytest.mark.django_db
def test_busy_lock_releases_task_via_retry(monkeypatch, stage_factory):
    """同设备锁被占（acks_late 重投撞上原件）→ 立即退出重试，而不是在任务里等待"""
    stage = stage_factory()

    @contextmanager
    def _busy(_device_id, timeout=600):
        yield False

    monkeypatch.setattr("analysis.flow_runtime.device_lock", _busy)

    with pytest.raises((Retry, DeviceBusyWaitError)) as excinfo:
        rebuild_access_flows(stage.pk)

    assert isinstance(excinfo.value, (Retry, DeviceBusyWaitError))
    assert "DeviceBusyWaitError" in repr(excinfo.value)
    stage.refresh_from_db()
    assert stage.status == "running", "重试期间阶段保持运行中"


def test_dispatch_switch_off_skips_write(stage_factory, monkeypatch):
    """ACCESS_FLOW_DISPATCH=false 时，已排队任务也直接跳过，不写库。"""
    stage = stage_factory()
    called: list = []
    monkeypatch.setattr("core.config.get_bool", lambda key: False if key == "ACCESS_FLOW_DISPATCH" else True)
    monkeypatch.setattr("analysis.tasks._apply_policies", lambda *args, **kwargs: called.append(1) or (0, 0, []))

    assert rebuild_access_flows(stage.pk) == 0
    assert called == []
    stage.refresh_from_db()
    assert stage.status == "success"
    assert stage.output_data == {"skipped": "ACCESS_FLOW_DISPATCH=false"}


def test_retry_seconds_and_write_defaults_are_valid():
    assert SETTING_DEFAULTS["ACCESS_FLOW_RETRY_SECONDS"] == 2
    assert isinstance(SETTING_DEFAULTS["ACCESS_FLOW_WRITE_THREADS"], int)
    assert SETTING_DEFAULTS["ACCESS_FLOW_WRITE_THREADS"] >= 1
    assert SETTING_DEFAULTS["ACCESS_FLOW_WRITE_BATCH"] > 0


def test_expected_retry_log_filter_drops_expected_waits_only():
    """背压 / 设备锁的预期重试不刷 Celery 的 retry 日志；真实异常重试仍保留。"""
    import logging

    from netops.celery import ExpectedRetryLogFilter

    filt = ExpectedRetryLogFilter()

    def record(message: str) -> logging.LogRecord:
        return logging.LogRecord("celery.app.trace", logging.INFO, __file__, 1, message, (), None)

    assert not filt.filter(record("Task analysis.run_access_flow_rebuild_stage[1] retry: Retry in 2s: BackpressureWaitError('x')"))
    assert not filt.filter(record("Task analysis.run_access_flow_rebuild_stage[1] retry: Retry in 2s: DeviceBusyWaitError('x')"))
    assert filt.filter(record("Task analysis.run_access_flow_rebuild_stage[1] retry: Retry in 2s: ConnectionError('x')"))


def test_expected_retry_log_filter_is_installed():
    import logging

    from netops.celery import ExpectedRetryLogFilter

    assert any(isinstance(existing, ExpectedRetryLogFilter) for existing in logging.getLogger("celery.app.trace").filters)


@pytest.mark.django_db
def test_first_run_writes_flows_and_signature(stage_factory):
    """首次重建：按 configs 当前签名写流/命中，切换 AccessFlowPolicy.signature/context。"""
    device = _device("_t_af_first")
    policy = _policy(device, "1")
    signatures = sync_policy_signatures(device)
    stage = stage_factory(target_id=device.pk)

    flows = rebuild_access_flows(stage.pk)

    assert flows == 1
    stage.refresh_from_db()
    task = Task.objects.get(pk=stage.task_id)
    assert stage.status == "success"
    assert task.status == "success"
    assert stage.output_data == {"flows": 1, "hits": 1, "policies": 1, "removed": 0}
    row = AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=policy.pk)
    assert row.signature == signatures[policy.pk]
    hit = AccessFlowHit.objects.get(policy=row)
    assert hit.policy_hash == signatures[policy.pk]
    assert AccessFlow.objects.filter(key_hash=hit.flow_key_id).exists()


@pytest.mark.django_db
def test_force_flag_rebuilds_without_signature_change(stage_factory):
    """强制重建：签名未变也重写流/命中，输出带 forced 标记。"""
    device = _device("_t_af_force")
    _policy(device, "1")
    sync_policy_signatures(device)
    rebuild_access_flows(stage_factory(target_id=device.pk).pk)
    stage = stage_factory(target_id=device.pk, params={"force": True})

    flows = rebuild_access_flows(stage.pk)

    assert flows == 1
    stage.refresh_from_db()
    assert stage.status == "success"
    assert stage.output_data["forced"] is True
    assert stage.output_data["policies"] == 1


@pytest.mark.django_db
def test_missing_config_signature_falls_back_to_model(stage_factory):
    """升级存量设备没有 ConfigSignature：不能误判为策略全删，应回退按当前模型计算并重建。"""
    device = _device("_t_af_no_sig")
    policy = _policy(device, "1")
    stage = stage_factory(target_id=device.pk)

    flows = rebuild_access_flows(stage.pk)

    assert flows == 1
    row = AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=policy.pk)
    assert row.signature and row.signature != ""
    assert AccessFlowHit.objects.filter(policy=row).count() == 1


@pytest.mark.django_db
def test_unchanged_signature_skips_write(stage_factory):
    """签名与已应用一致：不重建、不写库，阶段直接 success + skipped。"""
    device = _device("_t_af_same")
    _policy(device, "1")
    sync_policy_signatures(device)
    stage = stage_factory(target_id=device.pk)
    rebuild_access_flows(stage.pk)
    hit_count = AccessFlowHit.objects.count()

    stage2 = stage_factory(target_id=device.pk)
    assert rebuild_access_flows(stage2.pk) == 0

    stage2.refresh_from_db()
    assert stage2.status == "success"
    assert stage2.output_data == {"skipped": "策略未变化"}
    assert AccessFlowHit.objects.count() == hit_count


@pytest.mark.django_db(transaction=True)
def test_changed_policy_rewrites_only_it_and_cleans_old_hash(stage_factory, monkeypatch):
    """两条策略：只改一条 → 只有该策略重写；旧 hash 命中被清，未变策略命中保留。"""
    device = _device("_t_af_delta")
    policy_a = _policy(device, "1", src_ip="10.0.0.1", port="80", order=0)
    policy_b = _policy(device, "2", src_ip="10.0.0.5", port="443", order=1)
    sync_policy_signatures(device)
    rebuild_access_flows(stage_factory(target_id=device.pk).pk)
    old_sig_a = AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=policy_a.pk).signature
    old_sig_b = AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=policy_b.pk).signature
    old_hits_a = AccessFlowHit.objects.filter(policy__policy_pk=policy_a.pk).count()
    hits_b = AccessFlowHit.objects.filter(policy__policy_pk=policy_b.pk).count()

    policy_a.source_addresses.set([AddressBook.objects.create(device=device, name="new-src-a", address_type="subnet", ip_start="10.0.0.9", ip_end="10.0.0.9", ip_netmask="32")])
    signatures = sync_policy_signatures(device)

    stage = stage_factory(target_id=device.pk)
    rebuild_access_flows(stage.pk)

    new_row_a = AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=policy_a.pk)
    assert new_row_a.signature == signatures[policy_a.pk] != old_sig_a
    assert AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=policy_b.pk).signature == old_sig_b
    assert AccessFlowHit.objects.filter(policy__policy_pk=policy_a.pk, policy_hash=old_sig_a).count() == 0
    assert AccessFlowHit.objects.filter(policy__policy_pk=policy_a.pk).count() == old_hits_a
    assert set(AccessFlowHit.objects.filter(policy__policy_pk=policy_a.pk).values_list("flow_key__src_ip", flat=True)) == {"10.0.0.9"}
    assert AccessFlowHit.objects.filter(policy__policy_pk=policy_b.pk).count() == hits_b
    stage.refresh_from_db()
    assert stage.output_data == {"flows": 1, "hits": 1, "policies": 1, "removed": 0}


@pytest.mark.django_db
def test_removed_policy_cleans_hits_and_snapshot(stage_factory):
    """删除策略：命中和 AccessFlowPolicy 行清掉；流保留（只增不删，查询过滤）。"""
    device = _device("_t_af_removed")
    policy = _policy(device, "1")
    sync_policy_signatures(device)
    rebuild_access_flows(stage_factory(target_id=device.pk).pk)
    flow_count = AccessFlow.objects.count()

    policy.delete()
    sync_policy_signatures(device)
    stage = stage_factory(target_id=device.pk)
    rebuild_access_flows(stage.pk)

    assert not AccessFlowPolicy.objects.filter(device_id=device.pk).exists()
    assert not AccessFlowHit.objects.filter(policy__device_id=device.pk).exists()
    assert AccessFlow.objects.count() == flow_count, "flow 表不清理"
    stage.refresh_from_db()
    assert stage.output_data == {"flows": 0, "hits": 0, "policies": 0, "removed": 1}


@pytest.mark.django_db(transaction=True)
def test_thread_pool_applies_multiple_policies(stage_factory, monkeypatch):
    """分片 + 线程池：多条变化策略跨策略分片写入并各自切换签名。"""
    from core import config

    real_get_int = config.get_int

    def _get_int(key: str) -> int:
        if key in ("ACCESS_FLOW_WRITE_THREADS", "ACCESS_FLOW_WRITE_BATCH"):
            return 2
        return real_get_int(key)

    monkeypatch.setattr(config, "get_int", _get_int)
    device = _device("_t_af_threads")
    policies = [_policy(device, str(index), src_ip=f"10.0.1.{index}", port=str(8000 + index), order=index) for index in range(3)]
    signatures = sync_policy_signatures(device)

    rebuild_access_flows(stage_factory(target_id=device.pk).pk)

    rows = {row.policy_pk: row.signature for row in AccessFlowPolicy.objects.filter(device_id=device.pk)}
    assert rows == {policy.pk: signatures[policy.pk] for policy in policies}
    assert AccessFlowHit.objects.filter(policy__device_id=device.pk).count() == 3


@pytest.mark.django_db
def test_deleted_device_finishes_as_skipped(stage_factory):
    """设备已删：阶段 success + skipped，任务按成功收尾。"""
    stage = stage_factory(target_id=987654)

    assert rebuild_access_flows(stage.pk) == 0

    stage.refresh_from_db()
    task = Task.objects.get(pk=stage.task_id)
    assert stage.status == "success"
    assert stage.output_data == {"skipped": "设备已删除"}
    assert task.status == "success"
    assert task.result["skipped"] == "设备已删除"


@pytest.mark.django_db
def test_missing_target_fails_stage(stage_factory):
    """任务没有设备目标：阶段与任务都失败，原因落在 Stage.error_message。"""
    stage = stage_factory(target_id=None, target_type="")

    with pytest.raises(ValueError, match="缺少设备目标"):
        rebuild_access_flows(stage.pk)

    stage.refresh_from_db()
    task = Task.objects.get(pk=stage.task_id)
    assert stage.status == "failed"
    assert "缺少设备目标" in stage.error_message
    assert task.status == "failed"
