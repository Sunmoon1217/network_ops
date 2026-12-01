"""巡检任务：任务名对账、调度投递、写库幂等与物化、滚存清理边界。"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from django.conf import settings
from django.utils import timezone

from analysis import tasks as analysis_tasks
from analysis.models import (
    DashboardMetric,
    DeviceMetricDaily,
    InspectionConfig,
    InspectionDeviceTarget,
    InspectionRun,
    InspectionTarget,
    InterfaceMetricDaily,
)
from core import tasktypes
from core.models import Stage, Task
from ingest import tasks as ingest_tasks
from ingest.collectors import inspection as inspection_collector

DAY = "2026-11-24"


def test_task_names_match_settings():
    assert getattr(analysis_tasks.inspection_tick, "name") == settings.INSPECTION_TICK_TASK
    assert getattr(analysis_tasks.dispatch_inspection, "name") == settings.INSPECTION_DISPATCH_TASK
    assert getattr(analysis_tasks.run_inspection_write_stage, "name") == settings.INSPECTION_WRITE_TASK
    assert getattr(analysis_tasks.prune_inspection, "name") == settings.INSPECTION_PRUNE_TASK
    assert getattr(analysis_tasks.run_inspection_prune_stage, "name") == settings.INSPECTION_PRUNE_STAGE_TASK
    assert getattr(ingest_tasks.run_inspection_collect_stage, "name") == settings.INSPECTION_COLLECT_TASK


def test_inspection_registers_task_type_and_stages():
    """巡检一次采集 = 一条 Task：首阶段采集（ingest 注册），写库阶段由 analysis 注册。"""
    assert tasktypes.first_stage_of(settings.INSPECTION_RUN_TASK_TYPE) == "inspection_collect"
    assert tasktypes.handler_for("inspection_collect") is ingest_tasks.run_inspection_collect_stage
    assert tasktypes.handler_for("inspection_write") is analysis_tasks.run_inspection_write_stage
    assert not tasktypes.is_creatable_task_type(settings.INSPECTION_RUN_TASK_TYPE)

    assert tasktypes.first_stage_of(settings.INSPECTION_PRUNE_TASK_TYPE) == settings.INSPECTION_PRUNE_TASK_TYPE
    assert tasktypes.handler_for(settings.INSPECTION_PRUNE_TASK_TYPE) is analysis_tasks.run_inspection_prune_stage
    assert not tasktypes.is_creatable_task_type(settings.INSPECTION_PRUNE_TASK_TYPE)


@pytest.mark.django_db
def test_dispatch_creates_task_with_enabled_targets_and_window(monkeypatch):
    InspectionTarget.objects.create(host="SW-1", ifname="GE1/0/1", enabled=True)
    InspectionTarget.objects.create(host="SW-2", ifname="GE1/0/2", enabled=False)
    InspectionDeviceTarget.objects.create(host="SW-1", enabled=True)
    InspectionDeviceTarget.objects.create(host="SW-9", enabled=False)
    calls: list[tuple[str, dict]] = []

    def _fake_create(task_type, **kwargs):
        calls.append((task_type, kwargs))
        return SimpleNamespace(pk=1)

    monkeypatch.setattr("core.tasks.create_task", _fake_create)

    result = analysis_tasks.dispatch_inspection(DAY, DAY)

    assert result == {"date_start": DAY, "date_end": DAY, "targets": 1, "device_hosts": 1}
    assert calls[0][0] == settings.INSPECTION_RUN_TASK_TYPE
    kwargs = calls[0][1]
    assert kwargs["target_label"] == f"巡检 {DAY} ~ {DAY}"
    params = kwargs["params"]
    assert (params["date_start"], params["date_end"]) == (DAY, DAY)
    assert [row["host"] for row in params["targets"]] == ["SW-1"]
    assert params["device_hosts"] == ["SW-1"]
    assert params["window_start"] == "00:00:00"
    assert params["window_end"] == "23:59:00"


@pytest.mark.django_db
def test_tick_only_dispatches_at_configured_minute_once_per_day(monkeypatch):
    config = InspectionConfig.load()
    config.schedule_hour = 6
    config.schedule_minute = 30
    config.save()
    now = timezone.localtime().replace(hour=6, minute=30, second=0, microsecond=0)
    calls: list[str] = []

    def _fake_create(task_type, **kwargs):
        calls.append(task_type)
        return SimpleNamespace(pk=1)

    monkeypatch.setattr("core.tasks.create_task", _fake_create)

    with patch("django.utils.timezone.localtime", return_value=now):
        first = analysis_tasks.inspection_tick()
        second = analysis_tasks.inspection_tick()

    assert calls == [settings.INSPECTION_RUN_TASK_TYPE]
    assert first["device_hosts"] == 0
    assert second == {"skipped": "already-dispatched"}
    config.refresh_from_db()
    assert config.last_dispatch_date == now.date()


@pytest.mark.django_db
def test_tick_skips_before_configured_time(monkeypatch):
    config = InspectionConfig.load()
    config.schedule_hour = 6
    config.schedule_minute = 30
    config.save()
    now = timezone.localtime().replace(hour=5, minute=0, second=0, microsecond=0)
    calls: list[str] = []

    def _fake_create(task_type, **kwargs):
        calls.append(task_type)
        return SimpleNamespace(pk=1)

    monkeypatch.setattr("core.tasks.create_task", _fake_create)

    with patch("django.utils.timezone.localtime", return_value=now):
        assert analysis_tasks.inspection_tick() == {"skipped": "not-scheduled"}

    assert calls == []


def _payload(devices=None, interfaces=None):
    now = timezone.now().isoformat()
    return {
        "date_start": DAY,
        "date_end": DAY,
        "devices": devices if devices is not None else [{"date": DAY, "host": "SW-1", "cpu_avg": 10.0, "cpu_max": 20.0, "memory_avg": 30.0, "memory_max": 40.0, "payload": {}}],
        "interfaces": interfaces
        if interfaces is not None
        else [
            {
                "date": DAY,
                "host": "SW-1",
                "ifname": "GE1/0/1",
                "in_bps_avg": 100.0,
                "in_bps_max": 200.0,
                "out_bps_avg": 50.0,
                "out_bps_max": 80.0,
                "in_usage_avg": 10.0,
                "in_usage_max": 20.0,
                "out_usage_avg": 5.0,
                "out_usage_max": 8.0,
                "payload": {},
            }
        ],
        "run": {"status": "success", "device_count": 1, "interface_count": 1, "started_at": now, "finished_at": now, "error": ""},
    }


@pytest.mark.django_db
def test_write_is_idempotent_and_materializes_dashboard():
    analysis_tasks.write_inspection_payload(_payload())
    analysis_tasks.write_inspection_payload(_payload())

    assert DeviceMetricDaily.objects.count() == 1
    assert InterfaceMetricDaily.objects.count() == 1
    assert InspectionRun.objects.count() == 1

    metric = DashboardMetric.objects.get(panel="inspection", group="device", name="list")
    assert metric.list_value == [{"name": "SW-1", "cpu_avg": 10.0, "cpu_max": 20.0, "memory_avg": 30.0, "memory_max": 40.0}]


@pytest.mark.django_db
def test_write_without_devices_keeps_previous_materialization():
    """采集失败 / 无数据时不清空上次成功的大屏数据。"""
    analysis_tasks.write_inspection_payload(_payload())
    analysis_tasks.write_inspection_payload(_payload(devices=[], interfaces=[]))

    metric = DashboardMetric.objects.get(panel="inspection", group="device", name="list")
    assert len(metric.list_value) == 1


def _run_task(params=None):
    return Task.objects.create(task_type=settings.INSPECTION_RUN_TASK_TYPE, params=params or {}, target_label="巡检", status="pending")


@pytest.mark.django_db
def test_collect_stage_advances_to_write_and_completes_task(eager_celery):
    """采集阶段把 payload 落在 Stage.output_data，写库阶段接着跑完，任务两阶段成功。"""
    task = _run_task({"date_start": DAY, "date_end": DAY})
    stage = Stage.objects.create(task=task, stage_type="inspection_collect", status="pending")

    with patch.object(inspection_collector, "collect", new=AsyncMock(return_value=_payload())):
        ingest_tasks.run_inspection_collect_stage(stage.pk)

    task.refresh_from_db()
    assert [s.stage_type for s in task.stages.all()] == ["inspection_collect", "inspection_write"]
    assert task.status == "success"
    assert InspectionRun.objects.get(date=DAY).status == "success"
    assert DeviceMetricDaily.objects.filter(date=DAY).exists()


@pytest.mark.django_db
def test_collect_failure_still_writes_failed_run_and_fails_task(eager_celery):
    """采集失败：failed payload 仍交给写库阶段落批次，但任务必须收尾为失败。"""
    task = _run_task({"date_start": DAY, "date_end": DAY})
    stage = Stage.objects.create(task=task, stage_type="inspection_collect", status="pending")

    with patch.object(inspection_collector, "collect", new=AsyncMock(side_effect=RuntimeError("zabbix down"))):
        ingest_tasks.run_inspection_collect_stage(stage.pk)

    task.refresh_from_db()
    stages = {s.stage_type: s for s in task.stages.all()}
    assert stages["inspection_collect"].status == "success"
    assert stages["inspection_write"].status == "failed"
    assert "zabbix down" in stages["inspection_write"].error_message
    assert task.status == "failed"

    run = InspectionRun.objects.get(date=DAY)
    assert run.status == "failed"
    assert "zabbix down" in run.error


@pytest.mark.django_db
def test_write_stage_without_collect_payload_fails():
    task = _run_task()
    stage = Stage.objects.create(task=task, stage_type="inspection_write", status="pending")

    with pytest.raises(ValueError, match="采集结果缺失"):
        analysis_tasks.run_inspection_write_stage(stage.pk)

    task.refresh_from_db()
    assert task.status == "failed"


@pytest.mark.django_db
def test_prune_scheduler_creates_task(monkeypatch):
    """beat 的 prune_inspection 只建任务，不在调度进程里做清理。"""
    calls: list[tuple[str, dict]] = []

    def _fake_create(task_type, **kwargs):
        calls.append((task_type, kwargs))
        return SimpleNamespace(pk=7)

    monkeypatch.setattr("core.tasks.create_task", _fake_create)

    assert analysis_tasks.prune_inspection() == {"task_id": 7}
    assert calls == [(settings.INSPECTION_PRUNE_TASK_TYPE, {"target_label": "巡检滚存"})]


@pytest.mark.django_db
def test_prune_stage_removes_rows_older_than_retention(settings):
    settings.INSPECTION_RETENTION_DAYS = 365
    today = timezone.localdate()
    old = today - timedelta(days=400)
    recent = today - timedelta(days=10)

    DeviceMetricDaily.objects.create(date=old, host="OLD")
    DeviceMetricDaily.objects.create(date=recent, host="NEW")
    InterfaceMetricDaily.objects.create(date=old, host="OLD", ifname="GE1/0/1")
    InspectionRun.objects.create(date=old, status="success", started_at=timezone.now())

    task = Task.objects.create(task_type=settings.INSPECTION_PRUNE_TASK_TYPE, target_label="巡检滚存")
    stage = Stage.objects.create(task=task, stage_type=settings.INSPECTION_PRUNE_TASK_TYPE, status="pending")
    result = analysis_tasks.run_inspection_prune_stage(stage.pk)

    assert result["devices"] == 1
    assert result["interfaces"] == 1
    assert result["runs"] == 1
    assert list(DeviceMetricDaily.objects.values_list("host", flat=True)) == ["NEW"]
    assert not InterfaceMetricDaily.objects.exists()
    assert not InspectionRun.objects.exists()

    stage.refresh_from_db()
    task.refresh_from_db()
    assert stage.status == "success"
    assert stage.output_data["devices"] == 1
    assert task.status == "success"


@pytest.mark.django_db
def test_prune_stage_skipped_when_retention_is_zero(settings):
    settings.INSPECTION_RETENTION_DAYS = 0
    DeviceMetricDaily.objects.create(date=timezone.localdate() - timedelta(days=1000), host="KEEP")

    task = Task.objects.create(task_type=settings.INSPECTION_PRUNE_TASK_TYPE, target_label="巡检滚存")
    stage = Stage.objects.create(task=task, stage_type=settings.INSPECTION_PRUNE_TASK_TYPE, status="pending")
    assert analysis_tasks.run_inspection_prune_stage(stage.pk) == {"skipped": True}

    task.refresh_from_db()
    stage.refresh_from_db()
    assert DeviceMetricDaily.objects.count() == 1
    assert stage.status == "success"
    assert "保留期为 0" in stage.output_data["skipped"]
    assert task.status == "success"
    assert task.result["skipped"]
