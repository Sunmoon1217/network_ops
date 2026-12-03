"""巡检任务：任务名对账、调度投递、缓存回写、写库幂等与物化、滚存清理边界。"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from django.conf import settings
from django.utils import timezone

from analysis import tasks as analysis_tasks
from analysis.models import (
    DashboardMetric,
    InspectionConfig,
    InspectionMetricDaily,
    InspectionRun,
    InspectionSample,
    InspectionTarget,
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
    InspectionTarget.objects.create(topic="设备", host_param="SW-1", item_param="cpu", enabled=True)
    InspectionTarget.objects.create(topic="设备", host_param="SW-2", item_param="cpu", enabled=False)
    calls: list[tuple[str, dict]] = []

    def _fake_create(task_type, **kwargs):
        calls.append((task_type, kwargs))
        return SimpleNamespace(pk=1)

    monkeypatch.setattr("core.tasks.create_task", _fake_create)

    result = analysis_tasks.dispatch_inspection(DAY, DAY)

    assert result == {"date_start": DAY, "date_end": DAY, "targets": 1}
    assert calls[0][0] == settings.INSPECTION_RUN_TASK_TYPE
    kwargs = calls[0][1]
    assert kwargs["target_label"] == f"巡检 {DAY} ~ {DAY}"
    params = kwargs["params"]
    assert (params["date_start"], params["date_end"]) == (DAY, DAY)
    assert [row["host_param"] for row in params["targets"]] == ["SW-1"]
    assert set(params["targets"][0]) == {"id", "topic", "host_param", "hostid", "item_param", "itemids"}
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
    assert first["targets"] == 0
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


def _target():
    return InspectionTarget.objects.create(topic="设备", host_param="SW-1", item_param="cpu")


def _payload(target_id):
    now = timezone.now().isoformat()
    return {
        "date_start": DAY,
        "date_end": DAY,
        "targets": [{"id": target_id, "hostid": "h-1", "itemids": ["cpu-1", "cpu-2"]}],
        "samples": [
            {"target_id": target_id, "date": DAY, "itemid": "cpu-1", "clock": 1000, "value": 10.0},
            {"target_id": target_id, "date": DAY, "itemid": "cpu-2", "clock": 1001, "value": 20.0},
        ],
        "stats": [{"target_id": target_id, "date": DAY, "host": "SW-1", "avg": 15.0, "max": 20.0, "min": 10.0, "count": 2}],
        "run": {"status": "success", "target_count": 1, "sample_count": 2, "started_at": now, "finished_at": now, "error": ""},
    }


@pytest.mark.django_db
def test_write_is_idempotent_and_materializes_dashboard():
    target = _target()
    analysis_tasks.write_inspection_payload(_payload(target.pk))
    analysis_tasks.write_inspection_payload(_payload(target.pk))

    assert InspectionSample.objects.count() == 2
    assert InspectionMetricDaily.objects.count() == 1
    assert InspectionRun.objects.count() == 1

    metric = DashboardMetric.objects.get(panel="inspection", group="device", name="list")
    assert metric.list_value == [{"name": "SW-1", "avg": 15.0, "max": 20.0, "count": 2}]


@pytest.mark.django_db
def test_write_resolves_target_cache():
    """解析结果回写目标缓存：下次采集直接按 ID 取数。"""
    target = _target()
    assert target.hostid == ""
    analysis_tasks.write_inspection_payload(_payload(target.pk))

    target.refresh_from_db()
    assert target.hostid == "h-1"
    assert target.itemids == ["cpu-1", "cpu-2"]


@pytest.mark.django_db
def test_write_without_rows_keeps_previous_materialization():
    """采集失败 / 无数据时不清空上次成功的大屏数据。"""
    target = _target()
    analysis_tasks.write_inspection_payload(_payload(target.pk))
    empty = _payload(target.pk)
    empty.update({"targets": [], "samples": [], "stats": []})
    analysis_tasks.write_inspection_payload(empty)

    metric = DashboardMetric.objects.get(panel="inspection", group="device", name="list")
    assert len(metric.list_value) == 1


def _run_task(params=None):
    return Task.objects.create(task_type=settings.INSPECTION_RUN_TASK_TYPE, params=params or {}, target_label="巡检", status="pending")


@pytest.mark.django_db
def test_collect_stage_advances_to_write_and_completes_task(eager_celery):
    """采集阶段把 payload 落在 Stage.output_data，写库阶段接着跑完，任务两阶段成功。"""
    target = _target()
    task = _run_task({"date_start": DAY, "date_end": DAY})
    stage = Stage.objects.create(task=task, stage_type="inspection_collect", status="pending")

    with patch.object(inspection_collector, "collect", new=AsyncMock(return_value=_payload(target.pk))):
        ingest_tasks.run_inspection_collect_stage(stage.pk)

    task.refresh_from_db()
    assert [s.stage_type for s in task.stages.all()] == ["inspection_collect", "inspection_write"]
    assert task.status == "success"
    assert InspectionRun.objects.get(date=DAY).status == "success"
    assert InspectionMetricDaily.objects.filter(date=DAY).exists()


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
def test_prune_stage_removes_rows_older_than_retention():
    config = InspectionConfig.load()
    config.retention_days = 365
    config.save()
    today = timezone.localdate()
    old = today - timedelta(days=400)
    recent = today - timedelta(days=10)
    target = _target()

    InspectionSample.objects.create(target=target, date=old, itemid="cpu-1", clock=1, value=1.0)
    InspectionSample.objects.create(target=target, date=recent, itemid="cpu-1", clock=2, value=2.0)
    InspectionMetricDaily.objects.create(target=target, date=old, avg=1.0)
    InspectionRun.objects.create(date=old, status="success", started_at=timezone.now())

    task = Task.objects.create(task_type=settings.INSPECTION_PRUNE_TASK_TYPE, target_label="巡检滚存")
    stage = Stage.objects.create(task=task, stage_type=settings.INSPECTION_PRUNE_TASK_TYPE, status="pending")
    result = analysis_tasks.run_inspection_prune_stage(stage.pk)

    assert result["samples"] == 1
    assert result["metrics"] == 1
    assert result["runs"] == 1
    assert InspectionSample.objects.filter(date=old).exists() is False
    assert InspectionMetricDaily.objects.count() == 0
    assert not InspectionRun.objects.exists()

    stage.refresh_from_db()
    task.refresh_from_db()
    assert stage.status == "success"
    assert stage.output_data["samples"] == 1
    assert task.status == "success"


@pytest.mark.django_db
def test_prune_stage_skipped_when_retention_is_zero():
    config = InspectionConfig.load()
    config.retention_days = 0
    config.save()
    target = _target()
    InspectionSample.objects.create(target=target, date=timezone.localdate() - timedelta(days=1000), itemid="cpu-1", clock=1, value=1.0)

    task = Task.objects.create(task_type=settings.INSPECTION_PRUNE_TASK_TYPE, target_label="巡检滚存")
    stage = Stage.objects.create(task=task, stage_type=settings.INSPECTION_PRUNE_TASK_TYPE, status="pending")
    assert analysis_tasks.run_inspection_prune_stage(stage.pk) == {"skipped": True}

    task.refresh_from_db()
    stage.refresh_from_db()
    assert InspectionSample.objects.count() == 1
    assert stage.status == "success"
    assert "保留期为 0" in stage.output_data["skipped"]
    assert task.status == "success"
    assert task.result["skipped"]
