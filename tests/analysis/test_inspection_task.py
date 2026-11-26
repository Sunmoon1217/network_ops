"""巡检任务：任务名对账、调度投递、缓存回写、写库幂等与物化、滚存清理边界。"""

from datetime import timedelta
from unittest.mock import patch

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
from ingest import tasks as ingest_tasks

DAY = "2026-11-24"


def test_task_names_match_settings():
    assert getattr(analysis_tasks.inspection_tick, "name") == settings.INSPECTION_TICK_TASK
    assert getattr(analysis_tasks.dispatch_inspection, "name") == settings.INSPECTION_DISPATCH_TASK
    assert getattr(analysis_tasks.write_inspection, "name") == settings.INSPECTION_WRITE_TASK
    assert getattr(analysis_tasks.prune_inspection, "name") == settings.INSPECTION_PRUNE_TASK
    assert getattr(ingest_tasks.collect_inspection, "name") == settings.INSPECTION_COLLECT_TASK


@pytest.mark.django_db
def test_dispatch_sends_only_enabled_targets_and_window():
    InspectionTarget.objects.create(topic="设备", host_param="SW-1", item_param="cpu", enabled=True)
    InspectionTarget.objects.create(topic="设备", host_param="SW-2", item_param="cpu", enabled=False)

    with patch("celery.current_app.send_task") as send:
        result = analysis_tasks.dispatch_inspection(DAY, DAY)

    assert result == {"date_start": DAY, "date_end": DAY, "targets": 1}
    assert send.call_args.args[0] == settings.INSPECTION_COLLECT_TASK
    kwargs = send.call_args.kwargs["kwargs"]
    assert (kwargs["date_start"], kwargs["date_end"]) == (DAY, DAY)
    assert [row["host_param"] for row in kwargs["targets"]] == ["SW-1"]
    assert set(kwargs["targets"][0]) == {"id", "topic", "host_param", "hostid", "item_param", "itemids"}
    assert kwargs["window_start"] == "00:00:00"
    assert kwargs["window_end"] == "23:59:00"


@pytest.mark.django_db
def test_tick_only_dispatches_at_configured_minute_once_per_day():
    config = InspectionConfig.load()
    config.schedule_hour = 6
    config.schedule_minute = 30
    config.save()
    now = timezone.localtime().replace(hour=6, minute=30, second=0, microsecond=0)

    with patch("django.utils.timezone.localtime", return_value=now), patch("celery.current_app.send_task") as send:
        first = analysis_tasks.inspection_tick()
        second = analysis_tasks.inspection_tick()

    assert send.call_count == 1
    assert first["targets"] == 0
    assert second == {"skipped": "already-dispatched"}
    config.refresh_from_db()
    assert config.last_dispatch_date == now.date()


@pytest.mark.django_db
def test_tick_skips_before_configured_time():
    config = InspectionConfig.load()
    config.schedule_hour = 6
    config.schedule_minute = 30
    config.save()
    now = timezone.localtime().replace(hour=5, minute=0, second=0, microsecond=0)

    with patch("django.utils.timezone.localtime", return_value=now), patch("celery.current_app.send_task") as send:
        assert analysis_tasks.inspection_tick() == {"skipped": "not-scheduled"}

    assert send.call_count == 0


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
    analysis_tasks.write_inspection(_payload(target.pk))
    analysis_tasks.write_inspection(_payload(target.pk))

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
    analysis_tasks.write_inspection(_payload(target.pk))

    target.refresh_from_db()
    assert target.hostid == "h-1"
    assert target.itemids == ["cpu-1", "cpu-2"]


@pytest.mark.django_db
def test_write_without_rows_keeps_previous_materialization():
    """采集失败 / 无数据时不清空上次成功的大屏数据。"""
    target = _target()
    analysis_tasks.write_inspection(_payload(target.pk))
    empty = _payload(target.pk)
    empty.update({"targets": [], "samples": [], "stats": []})
    analysis_tasks.write_inspection(empty)

    metric = DashboardMetric.objects.get(panel="inspection", group="device", name="list")
    assert len(metric.list_value) == 1


@pytest.mark.django_db
def test_prune_removes_rows_older_than_retention(settings):
    settings.INSPECTION_RETENTION_DAYS = 365
    today = timezone.localdate()
    old = today - timedelta(days=400)
    recent = today - timedelta(days=10)
    target = _target()

    InspectionSample.objects.create(target=target, date=old, itemid="cpu-1", clock=1, value=1.0)
    InspectionSample.objects.create(target=target, date=recent, itemid="cpu-1", clock=2, value=2.0)
    InspectionMetricDaily.objects.create(target=target, date=old, avg=1.0)
    InspectionRun.objects.create(date=old, status="success", started_at=timezone.now())

    result = analysis_tasks.prune_inspection()

    assert result["samples"] == 1
    assert result["metrics"] == 1
    assert result["runs"] == 1
    assert InspectionSample.objects.count() == 1
    assert InspectionMetricDaily.objects.count() == 0
    assert not InspectionRun.objects.exists()


@pytest.mark.django_db
def test_prune_skipped_when_retention_is_zero(settings):
    settings.INSPECTION_RETENTION_DAYS = 0
    target = _target()
    InspectionSample.objects.create(target=target, date=timezone.localdate() - timedelta(days=1000), itemid="cpu-1", clock=1, value=1.0)

    assert analysis_tasks.prune_inspection() == {"skipped": True}
    assert InspectionSample.objects.count() == 1
