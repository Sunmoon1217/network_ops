"""访问流重建任务（analysis.run_access_flow_rebuild_stage）的契约。

守护四点：

- **任务名与任务类型**：settings.ACCESS_FLOW_TASK（装饰器 name / 路由 key）与
  settings.ACCESS_FLOW_TASK_TYPE（core 注册键）分离且一致可用；
- **只在本任务上开 acks_late**：worker 崩溃任务能重投；但绝不能泄漏成全局设置
  （现有采集/解析/存储三阶段任务的行为不许被顺手改掉）；
- **独立队列路由**：access_flow 与 celery（默认队列）隔离，堵了不拖垮别的任务；
- **背压与锁竞争走 self.retry 而不是 sleep**：发现下游积压/锁被占就立刻结束任务
  释放 worker 进程；阶段与任务保持 running，由 Celery 重投同一阶段。
"""

from contextlib import contextmanager

import pytest
from celery.exceptions import Retry
from django.conf import settings

from analysis.tasks import BackpressureWaitError, DeviceBusyWaitError, rebuild_access_flows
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


@pytest.mark.django_db
def test_backpressure_releases_task_via_retry(monkeypatch, stage_factory):
    """队列积压超阈值 → self.retry（任务结束、进程释放），而不是在任务里等待"""
    stage = stage_factory()
    monkeypatch.setattr("analysis.access_stream.backlog", lambda: SETTING_DEFAULTS["ACCESS_FLOW_MAX_QUEUE"] + 1)

    with pytest.raises((Retry, BackpressureWaitError)) as excinfo:
        rebuild_access_flows(stage.pk)

    assert isinstance(excinfo.value, (Retry, BackpressureWaitError))
    assert "BackpressureWaitError" in repr(excinfo.value)
    stage.refresh_from_db()
    stage.task.refresh_from_db()
    assert stage.status == "running", "重试期间阶段保持运行中"
    assert stage.task.status == "running", "任务不能被中途判失败"


@pytest.mark.django_db
def test_busy_lock_releases_task_via_retry(monkeypatch, stage_factory):
    """同设备锁被占（acks_late 重投撞上原件）→ 同样立刻退出重试"""
    stage = stage_factory()
    monkeypatch.setattr("analysis.access_stream.backlog", lambda: 0)

    @contextmanager
    def _busy(_device_id, timeout=600):
        yield False

    monkeypatch.setattr("analysis.access_stream.device_lock", _busy)

    with pytest.raises((Retry, DeviceBusyWaitError)) as excinfo:
        rebuild_access_flows(stage.pk)

    assert isinstance(excinfo.value, (Retry, DeviceBusyWaitError))
    assert "DeviceBusyWaitError" in repr(excinfo.value)


def test_dispatch_switch_off_skips_publish(monkeypatch, stage_factory):
    """ACCESS_FLOW_DISPATCH=false 时，已排队任务也直接跳过，不投递 Stream。"""
    stage = stage_factory()
    called: list = []
    monkeypatch.setattr("core.config.get_bool", lambda key: False if key == "ACCESS_FLOW_DISPATCH" else True)
    monkeypatch.setattr("analysis.access_stream.publish", lambda *args, **kwargs: called.append(1) or 0)

    assert rebuild_access_flows(stage.pk) == 0
    assert called == []
    stage.refresh_from_db()
    assert stage.status == "success"
    assert stage.output_data == {"skipped": "ACCESS_FLOW_DISPATCH=false"}


def test_retry_seconds_has_valid_default():
    assert SETTING_DEFAULTS["ACCESS_FLOW_RETRY_SECONDS"] == 2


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
def test_success_marks_stage_and_task_done(monkeypatch, stage_factory):
    """展开 + 投递成功：阶段 success（带 flows 计数），单阶段任务随之 success。"""
    from assets.models import Device

    device = Device.objects.create(hostname="_t_af_ok", device_type="firewall")
    stage = stage_factory(target_id=device.pk)
    published = []

    monkeypatch.setattr("analysis.access_stream.backlog", lambda: 0)
    monkeypatch.setattr("analysis.policy_expand.iter_device_flows", lambda _device: ["flow-1", "flow-2"])
    monkeypatch.setattr("analysis.access_stream.stored_signature", lambda _client, _device_id: None)
    monkeypatch.setattr("analysis.access_stream.publish", lambda d, flows, **kwargs: published.append((d.pk, list(flows), kwargs)) or 2)

    @contextmanager
    def _free(_device_id, timeout=600):
        yield True

    monkeypatch.setattr("analysis.access_stream.device_lock", _free)

    assert rebuild_access_flows(stage.pk) == 2

    stage.refresh_from_db()
    task = Task.objects.get(pk=stage.task_id)
    assert stage.status == "success"
    assert stage.completed_at is not None
    assert stage.output_data == {"flows": 2}
    assert task.status == "success"
    assert task.completed_at is not None
    assert published == [(device.pk, ["flow-1", "flow-2"], {"signatures": "{}"})]


@pytest.mark.django_db
def test_unchanged_signature_skips_publish(monkeypatch, stage_factory):
    """每策略签名与基线一致：未变策略不展开、不投递，阶段直接 success + skipped。"""
    from assets.models import Device

    device = Device.objects.create(hostname="_t_af_sig_skip", device_type="firewall")
    stage = stage_factory(target_id=device.pk, params={"policy_hashes": {"1": "same", "2": "same2"}})
    published: list = []

    monkeypatch.setattr("analysis.access_stream.backlog", lambda: 0)
    monkeypatch.setattr("analysis.access_stream.stored_signature", lambda _client, _device_id: {1: "same", 2: "same2"})
    monkeypatch.setattr("analysis.access_stream.publish", lambda *args, **kwargs: published.append(1) or 0)

    @contextmanager
    def _free(_device_id, timeout=600):
        yield True

    monkeypatch.setattr("analysis.access_stream.device_lock", _free)

    assert rebuild_access_flows(stage.pk) == 0

    assert published == []
    stage.refresh_from_db()
    assert stage.status == "success"
    assert stage.output_data == {"skipped": "策略未变化"}


@pytest.mark.django_db
def test_delta_publishes_only_changed_and_removed_policies(monkeypatch, stage_factory):
    """有基线且部分变化：只展开/投递变化策略，已删除策略随 delta 下发。"""
    from assets.models import Device

    device = Device.objects.create(hostname="_t_af_delta", device_type="firewall")
    stage = stage_factory(target_id=device.pk, params={"policy_hashes": {"1": "new", "2": "same"}})
    captured: dict = {}

    def _publish(_device, flows, **kwargs):
        captured["flows"] = list(flows)
        captured["kwargs"] = kwargs
        return 2

    monkeypatch.setattr("analysis.access_stream.backlog", lambda: 0)
    monkeypatch.setattr("analysis.access_stream.stored_signature", lambda _client, _device_id: {1: "old", 2: "same", 3: "gone"})
    monkeypatch.setattr("analysis.policy_expand.iter_selected_flows", lambda _device, pks: [f"flow-{pk}" for pk in pks])
    monkeypatch.setattr("analysis.access_stream.publish", _publish)

    @contextmanager
    def _free(_device_id, timeout=600):
        yield True

    monkeypatch.setattr("analysis.access_stream.device_lock", _free)

    assert rebuild_access_flows(stage.pk) == 2

    assert captured["flows"] == ["flow-1"]
    kwargs = captured["kwargs"]
    assert kwargs["mode"] == "delta"
    assert kwargs["delta"] == {"changed": [1], "removed": [3]}
    assert kwargs["signatures"] == '{"1":"new","2":"same"}'
    stage.refresh_from_db()
    assert stage.status == "success"
    assert stage.output_data == {"flows": 2, "delta": {"changed": 1, "removed": 1}}


@pytest.mark.django_db
def test_deleted_device_finishes_as_skipped(monkeypatch, stage_factory):
    """设备已删：阶段 success + skipped，任务按成功收尾，不留下永远运行中的记录。"""
    stage = stage_factory(target_id=987654)
    monkeypatch.setattr("analysis.access_stream.backlog", lambda: 0)

    @contextmanager
    def _free(_device_id, timeout=600):
        yield True

    monkeypatch.setattr("analysis.access_stream.device_lock", _free)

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


def test_backlog_threshold_has_valid_default():
    """背压旋钮的代码默认值是正整数；DB 未建行时 get_setting 回落该默认值"""
    assert isinstance(SETTING_DEFAULTS["ACCESS_FLOW_MAX_QUEUE"], int)
    assert SETTING_DEFAULTS["ACCESS_FLOW_MAX_QUEUE"] > 0
