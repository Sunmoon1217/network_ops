"""Dashboard 采集侧边界：任务留在 ingest、只按任务名字符串投递、不写业务库（异常只落任务记录）。

对照 ``tests/ingest/test_trigger.py`` 的同一条边界：投递侧不 import analysis。
"""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from core.models import Task
from ingest import tasks as ingest_tasks
from ingest.tasks import dashboard as dashboard_tasks

PAYLOAD = {
    "source": "zabbix",
    "batch_at": "2026-11-09T10:00:00+00:00",
    "metrics": [],
    "samples": [],
    "cases": [],
    "run": {
        "status": "success",
        "item_count": 0,
        "started_at": "2026-11-09T10:00:00+00:00",
        "finished_at": "2026-11-09T10:00:01+00:00",
        "error": "",
    },
}


def test_task_names_match_settings():
    """任务名唯一定义处 = settings 常量；装饰器 name= 与测试都对账同一处。

    统一走 ``getattr(task, "name")``：shared_task 包装后直接点 ``.name`` 过不了静态检查。
    """
    assert settings.DASHBOARD_WRITE_TASK == "ingest.write_dashboard"
    assert settings.DASHBOARD_COLLECT_TASK == "ingest.collect_dashboard"
    assert settings.DASHBOARD_LINK_CACHE_TASK == "ingest.refresh_link_cache"
    assert getattr(ingest_tasks.collect_dashboard, "name") == settings.DASHBOARD_COLLECT_TASK
    assert getattr(ingest_tasks.write_dashboard, "name") == settings.DASHBOARD_WRITE_TASK


@pytest.mark.django_db
def test_a_delivers_payload_directly(settings, monkeypatch):
    """A：payload 原样随消息投递，采集任务不碰业务库；成功心跳不建 Task。"""
    monkeypatch.setattr("core.config.get_bool", lambda key: False)
    with (
        patch("ingest.collectors.dashboard.collect", new=AsyncMock(return_value=PAYLOAD)),
        patch("celery.current_app.send_task") as send,
    ):
        ingest_tasks.collect_dashboard("zabbix")

    assert send.call_args.args[0] == settings.DASHBOARD_WRITE_TASK
    assert send.call_args.kwargs["args"][0] is PAYLOAD
    assert not Task.objects.exists(), "正常心跳不入表"


@pytest.mark.django_db
def test_c_delivers_only_redis_key(settings, monkeypatch):
    """C：payload 暂存 Redis，消息里只带 key。（django_db：入口会查外部连接健康门禁）"""
    monkeypatch.setattr("core.config.get_bool", lambda key: True)
    client = MagicMock()
    with (
        patch("ingest.collectors.dashboard.collect", new=AsyncMock(return_value=PAYLOAD)),
        patch.object(dashboard_tasks, "_dashboard_redis", return_value=client),
        patch("celery.current_app.send_task") as send,
    ):
        ingest_tasks.collect_dashboard("zabbix")

    delivery = send.call_args.kwargs["args"][0]
    assert set(delivery) == {"__redis_key__"}
    assert delivery["__redis_key__"].startswith("dashboard:batch:")
    client.set.assert_called_once()


def _failed_payload(error: str) -> dict:
    return {
        **PAYLOAD,
        "run": {**PAYLOAD["run"], "status": "failed", "error": error},
    }


@pytest.mark.django_db
def test_collect_failure_records_failed_task(settings):
    """采集失败（payload 自报 failed）也补一条失败 Task，但保持原行为不 raise。"""
    with (
        patch("ingest.collectors.dashboard.collect", new=AsyncMock(return_value=_failed_payload("zabbix down"))),
        patch("celery.current_app.send_task"),
    ):
        result = ingest_tasks.collect_dashboard("zabbix")

    assert result["run"]["status"] == "failed"
    task = Task.objects.get(task_type=settings.DASHBOARD_COLLECT_TASK_TYPE)
    assert task.status == "failed"
    assert "zabbix down" in task.error_message
    assert task.target_label == "zabbix"
    assert task.stages.get().status == "failed"


@pytest.mark.django_db
def test_collect_exception_records_task_and_raises(settings):
    """采集函数本身抛异常：先补失败记录，再照常上抛。"""
    with (
        patch("ingest.collectors.dashboard.collect", new=AsyncMock(side_effect=RuntimeError("boom"))),
        patch("celery.current_app.send_task"),
        pytest.raises(RuntimeError, match="boom"),
    ):
        ingest_tasks.collect_dashboard("zabbix")

    task = Task.objects.get(task_type=settings.DASHBOARD_COLLECT_TASK_TYPE)
    assert task.status == "failed"
    assert "boom" in task.error_message


@pytest.mark.django_db
def test_collect_integration_failure_logs_without_traceback(settings, caplog):
    """外部连接缺失 / 连接失败：只记一行 ERROR、落失败记录，不向 Celery 上抛 traceback。"""
    with caplog.at_level(logging.ERROR, logger=dashboard_tasks.__name__):
        with (
            patch("ingest.collectors.dashboard.collect", new=AsyncMock(side_effect=ImproperlyConfigured("autotask 未配置"))),
            patch("celery.current_app.send_task"),
        ):
            result = ingest_tasks.collect_dashboard("autotask")

    assert result["run"]["status"] == "failed"
    task = Task.objects.get(task_type=settings.DASHBOARD_COLLECT_TASK_TYPE)
    assert task.status == "failed"
    assert "autotask 未配置" in task.error_message
    errors = [row for row in caplog.records if "Dashboard 采集任务异常" in row.getMessage()]
    assert len(errors) == 1 and errors[0].exc_info is None


@pytest.mark.django_db
def test_send_failure_records_task_and_raises(settings):
    """投递写库任务失败也算异常：补记录并上抛，不能让心跳悄悄丢批次。"""
    with (
        patch("ingest.collectors.dashboard.collect", new=AsyncMock(return_value=PAYLOAD)),
        patch("celery.current_app.send_task", side_effect=RuntimeError("broker down")),
        pytest.raises(RuntimeError, match="broker down"),
    ):
        ingest_tasks.collect_dashboard("zabbix")

    task = Task.objects.get(task_type=settings.DASHBOARD_COLLECT_TASK_TYPE)
    assert task.status == "failed"
    assert "投递写库任务失败" in task.error_message
    assert "broker down" in task.error_message
