"""``manage.py dashboard collect``：默认投两个源、可指定源、``--sync`` 走本进程；
调度条目禁用时跳过对应源，``--force`` 强制。"""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django_celery_beat.models import PeriodicTask

from ingest import tasks as ingest_tasks

pytestmark = pytest.mark.django_db

SUMMARY = {"run": {"status": "success", "error": ""}, "metrics": 1, "cases": 0}


def _disable_entry(name):
    """播种后关掉一个调度条目（模拟 admin 开关动作）。"""
    call_command("seed", "periodic")
    PeriodicTask.objects.filter(name=name).update(enabled=False)


def test_default_enqueues_both_sources():
    with patch.object(ingest_tasks, "collect_dashboard") as collect:
        collect.delay.return_value.id = "fake-id"
        call_command("dashboard", "collect", stdout=StringIO())

    assert [call.args[0] for call in collect.delay.call_args_list] == ["zabbix", "autotask"]


def test_single_source_only_enqueues_that_one():
    with patch.object(ingest_tasks, "collect_dashboard") as collect:
        collect.delay.return_value.id = "fake-id"
        call_command("dashboard", "collect", "autotask", stdout=StringIO())

    collect.delay.assert_called_once_with("autotask")


def test_sync_runs_inline():
    out = StringIO()
    with patch.object(ingest_tasks, "collect_dashboard", return_value=SUMMARY) as collect:
        call_command("dashboard", "collect", "zabbix", "--sync", stdout=out)

    collect.assert_called_once_with("zabbix")
    collect.delay.assert_not_called()
    # 汇总行只打返回值里真实存在的键（引用已删的 samples 会直接 KeyError）
    assert "metrics=1" in out.getvalue()


def test_sync_non_success_run_raises():
    payload = {"run": {"status": "failed", "error": "采集炸了"}, "metrics": 0, "cases": 0}
    with patch.object(ingest_tasks, "collect_dashboard", return_value=payload):
        with pytest.raises(CommandError, match="采集炸了"):
            call_command("dashboard", "collect", "zabbix", "--sync", stdout=StringIO())


def test_unknown_source_rejected():
    with pytest.raises(CommandError, match="未知数据源"):
        call_command("dashboard", "collect", "nope", stdout=StringIO())


def test_disabled_entry_skips_source():
    _disable_entry("dashboard-collect-autotask")
    out = StringIO()
    with patch.object(ingest_tasks, "collect_dashboard") as collect:
        collect.delay.return_value.id = "fake-id"
        call_command("dashboard", "collect", stdout=out)

    assert [call.args[0] for call in collect.delay.call_args_list] == ["zabbix"]
    assert "dashboard-collect-autotask" in out.getvalue()
    assert "已禁用" in out.getvalue()


def test_force_overrides_disabled_entry():
    _disable_entry("dashboard-collect-autotask")
    out = StringIO()
    with patch.object(ingest_tasks, "collect_dashboard") as collect:
        collect.delay.return_value.id = "fake-id"
        call_command("dashboard", "collect", "--force", stdout=out)

    assert [call.args[0] for call in collect.delay.call_args_list] == ["zabbix", "autotask"]
