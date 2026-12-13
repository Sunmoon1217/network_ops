"""``refresh_link_cache`` 管理命令：--check 只校验、默认动作写缓存；
调度条目 dashboard-link-cache 禁用时跳过，--force 强制。"""

from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django_celery_beat.models import PeriodicTask

from ingest.collectors import link_cache

pytestmark = pytest.mark.django_db

SEED = Path(__file__).parent / "fixtures" / "links_seed.json"


@pytest.mark.django_db
def test_check_only_validates_config():
    call_command("migrate_links_to_db", "--file", str(SEED))
    out = StringIO()
    call_command("refresh_link_cache", "--check", stdout=out)

    text = out.getvalue()
    assert "配置校验通过" in text
    assert "链路: 10" in text


@pytest.mark.django_db
def test_refresh_command_writes_cache():
    call_command("migrate_links_to_db", "--file", str(SEED))
    out = StringIO()
    summary = {"points": 1, "targets": 2, "refreshed_at": "2026-11-11T10:00:00+00:00"}
    with patch.object(link_cache, "refresh_link_cache", return_value=summary) as mocked:
        call_command("refresh_link_cache", stdout=out)

    mocked.assert_called_once()
    assert "缓存已刷新" in out.getvalue()


@pytest.mark.django_db
def test_disabled_entry_skips_refresh():
    call_command("seed_periodic_tasks")
    PeriodicTask.objects.filter(name="dashboard-link-cache").update(enabled=False)
    out = StringIO()
    with patch.object(link_cache, "refresh_link_cache") as mocked:
        call_command("refresh_link_cache", stdout=out)

    mocked.assert_not_called()
    assert "dashboard-link-cache" in out.getvalue()
    assert "已禁用" in out.getvalue()


@pytest.mark.django_db
def test_disabled_entry_check_still_validates():
    """--check 只校验配置，不受调度条目开关影响。"""
    call_command("seed_periodic_tasks")
    PeriodicTask.objects.filter(name="dashboard-link-cache").update(enabled=False)
    call_command("migrate_links_to_db", "--file", str(SEED))
    out = StringIO()
    call_command("refresh_link_cache", "--check", stdout=out)

    assert "配置校验通过" in out.getvalue()


@pytest.mark.django_db
def test_force_overrides_disabled_entry():
    call_command("seed_periodic_tasks")
    PeriodicTask.objects.filter(name="dashboard-link-cache").update(enabled=False)
    call_command("migrate_links_to_db", "--file", str(SEED))
    out = StringIO()
    summary = {"points": 1, "targets": 2, "refreshed_at": "2026-11-11T10:00:00+00:00"}
    with patch.object(link_cache, "refresh_link_cache", return_value=summary) as mocked:
        call_command("refresh_link_cache", "--force", stdout=out)

    mocked.assert_called_once()
    assert "缓存已刷新" in out.getvalue()
