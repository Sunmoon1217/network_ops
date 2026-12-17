"""Dashboard 写库侧：任务名对账、A/C payload 解析、幂等 upsert。"""

import json
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from django.utils import timezone

from core.models import Task
from ingest import tasks as ingest_tasks
from ingest.models import CollectionRun, DashboardMetric, ItsmCase
from ingest.services import dashboard_writer
from ingest.tasks import dashboard as dashboard_tasks


def test_write_task_name_matches_settings():
    assert ingest_tasks.write_dashboard.name == settings.DASHBOARD_WRITE_TASK


def test_resolve_payload_a_returns_as_is():
    payload = {"source": "zabbix"}
    assert dashboard_tasks._resolve_payload(payload) is payload


def test_resolve_payload_c_reads_redis_key():
    client = MagicMock()
    client.get.return_value = json.dumps({"source": "autotask"})
    with patch.object(dashboard_tasks, "_dashboard_redis", return_value=client):
        result = dashboard_tasks._resolve_payload({"__redis_key__": "dashboard:batch:x"})
    assert result == {"source": "autotask"}
    client.delete.assert_called_once_with("dashboard:batch:x")


def test_resolve_payload_c_missing_key_fails_loud():
    client = MagicMock()
    client.get.return_value = None
    with patch.object(dashboard_tasks, "_dashboard_redis", return_value=client), pytest.raises(ValueError, match="已过期或丢失"):
        dashboard_tasks._resolve_payload({"__redis_key__": "dashboard:batch:x"})


@pytest.mark.django_db(transaction=True)
def test_write_dashboard_is_idempotent():
    """同一 payload 投递两次：唯一键 upsert，不产生重复行。"""
    now = timezone.now().isoformat()
    payload = {
        "source": "autotask",
        "batch_at": now,
        "metrics": [{"panel": "statusbar", "group": "devicecount", "name": "count", "value": None, "list_value": [{"count": 3}], "sampled_at": now}],
        "cases": [{"case_no": "GD-1", "title": "变更单", "applicant": "张三", "raw": {"case_no": "GD-1", "title": "变更单", "status": "成功"}}],
        "run": {"status": "success", "item_count": 3, "started_at": now, "finished_at": now, "error": ""},
    }
    ingest_tasks.write_dashboard(payload)
    ingest_tasks.write_dashboard(payload)

    assert DashboardMetric.objects.filter(panel="statusbar", group="devicecount", name="count").count() == 1
    assert DashboardMetric.objects.filter(panel="itsmtask", group="case", name="GD-1").count() == 1
    assert ItsmCase.objects.filter(case_no="GD-1", is_active=True).count() == 1
    assert CollectionRun.objects.count() == 2  # 每次批次都留痕，不覆盖
    assert not Task.objects.exists(), "正常心跳不入表"


@pytest.mark.django_db(transaction=True)
def test_write_dashboard_ignores_legacy_samples_key():
    """滚动升级期队列里的旧 payload 仍带 samples 键：忽略即可，不能整批回滚。"""
    now = timezone.now().isoformat()
    payload = {
        "source": "zabbix",
        "batch_at": now,
        "metrics": [{"panel": "devicestatus", "group": "switch", "name": "count", "value": 3, "list_value": [], "sampled_at": now}],
        "samples": [{"kind": "device_cpu", "scope": "switch", "subject": "SW-1", "metric_key": "cpu.util", "value": 12.5, "payload": {}, "sampled_at": now}],
        "cases": [],
        "run": {"status": "success", "item_count": 1, "started_at": now, "finished_at": now, "error": ""},
    }
    ingest_tasks.write_dashboard(payload)

    assert DashboardMetric.objects.filter(panel="devicestatus", group="switch", name="count").count() == 1
    assert CollectionRun.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_write_dashboard_records_failed_run_when_upsert_breaks():
    """写库失败不能只在 celery 里红一下：补一条 failed 的 CollectionRun（大屏新鲜度要靠它）。"""
    now = timezone.now().isoformat()
    payload = {
        "source": "zabbix",
        "batch_at": now,
        "metrics": [{"panel": "statusbar", "group": "devicecount", "name": "count", "value": None, "list_value": [{"count": 1}], "sampled_at": now}],
        "samples": [],
        "cases": [],
        "run": {"status": "success", "item_count": 1, "started_at": now, "finished_at": now, "error": ""},
    }

    with patch.object(dashboard_writer, "bulk_upsert", side_effect=RuntimeError("db down")), pytest.raises(RuntimeError, match="db down"):
        ingest_tasks.write_dashboard(payload)

    run = CollectionRun.objects.get()
    assert run.status == "failed"
    assert run.source == "zabbix"
    assert "db down" in run.error

    task = Task.objects.get(task_type=settings.DASHBOARD_WRITE_TASK_TYPE)
    assert task.status == "failed"
    assert "db down" in task.error_message
    assert task.target_label == "zabbix"
    assert task.stages.get().status == "failed"


@pytest.mark.django_db
def test_write_payload_resolve_failure_records_task():
    """payload 解析失败（Redis key 过期）也要进任务表，而不是只在 Celery 里红一次。"""
    client = MagicMock()
    client.get.return_value = None
    with patch.object(dashboard_tasks, "_dashboard_redis", return_value=client), pytest.raises(ValueError, match="已过期或丢失"):
        ingest_tasks.write_dashboard({"__redis_key__": "dashboard:batch:missing"})

    task = Task.objects.get(task_type=settings.DASHBOARD_WRITE_TASK_TYPE)
    assert task.status == "failed"
    assert "payload 解析失败" in task.error_message
