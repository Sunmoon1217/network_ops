"""``manage.py sync_aliyun slb``：默认投递 celery 任务、``--sync`` 走本进程、
``--dry-run`` 只试算；调度条目禁用时跳过，``--force`` 强制。"""

from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django_celery_beat.models import PeriodicTask

from ingest import tasks as ingest_tasks
from ingest.management.commands import sync_aliyun
from ingest.services import slb_sync

pytestmark = pytest.mark.django_db

SUMMARY = {"accounts": 2, "instances": 3, "listeners": 5, "created": 1, "updated": 1, "deleted": 0}


def _disable_entry():
    """播种后关掉 aliyun-slb-sync 条目（模拟 admin 开关动作）。"""
    call_command("seed", "periodic")
    PeriodicTask.objects.filter(name="aliyun-slb-sync").update(enabled=False)


def test_default_enqueues_task():
    with patch.object(ingest_tasks, "sync_aliyun_slb") as task:
        task.delay.return_value.id = "fake-id"
        call_command("sync_aliyun", "slb", stdout=StringIO())

    task.delay.assert_called_once_with(None, False)
    task.assert_not_called()


def test_sync_runs_inline():
    with patch.object(slb_sync, "run_sync", return_value=SUMMARY) as run:
        out = StringIO()
        call_command("sync_aliyun", "slb", "--sync", stdout=out)

    run.assert_called_once_with(account=None, prune=False, dry_run=False)
    assert "新增 1" in out.getvalue()


def test_dry_run_runs_inline_without_write():
    with patch.object(
        slb_sync,
        "run_sync",
        return_value={"accounts": 2, "instances": 3, "listeners": 5, "dry_run": True},
    ) as run:
        out = StringIO()
        call_command("sync_aliyun", "slb", "--dry-run", stdout=out)

    run.assert_called_once_with(account=None, prune=False, dry_run=True)
    assert "[dry-run]" in out.getvalue()


def test_account_and_prune_forwarded():
    with patch.object(ingest_tasks, "sync_aliyun_slb") as task:
        task.delay.return_value.id = "fake-id"
        call_command("sync_aliyun", "slb", "--account", "test", "--prune", stdout=StringIO())

    task.delay.assert_called_once_with("test", True)


def test_sync_failure_raises():
    with patch.object(slb_sync, "run_sync", side_effect=RuntimeError("云不可达")):
        with pytest.raises(CommandError, match="云不可达"):
            call_command("sync_aliyun", "slb", "--sync", stdout=StringIO())


def test_disabled_entry_skips():
    _disable_entry()
    out = StringIO()
    with patch.object(ingest_tasks, "sync_aliyun_slb") as task:
        with pytest.raises(CommandError, match="已禁用"):
            call_command("sync_aliyun", "slb", stdout=out)

    task.delay.assert_not_called()


def test_force_overrides_disabled_entry():
    _disable_entry()
    with patch.object(ingest_tasks, "sync_aliyun_slb") as task:
        task.delay.return_value.id = "fake-id"
        call_command("sync_aliyun", "slb", "--force", stdout=StringIO())

    task.delay.assert_called_once_with(None, False)


def test_vpc_target_dispatches_to_route_table_collector():
    """同一命令的 vpc 分支：走本进程采集，dry-run 不写库。"""
    with patch.object(sync_aliyun, "collect_route_tables", return_value=[]) as collect:
        with patch.object(sync_aliyun, "apply_aliyun_route_tables", return_value=SimpleNamespace(created=0, updated=0, deleted=0)):
            out = StringIO()
            call_command("sync_aliyun", "vpc", "--account", "test", "--dry-run", stdout=out)

    collect.assert_called_once_with("test")
    assert "[dry-run]" in out.getvalue()
