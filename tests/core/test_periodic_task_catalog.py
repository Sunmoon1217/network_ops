"""任务目录播种与开关：seed_periodic_tasks 幂等、调度以 DB 为准（不被重复播种还原）。

核心契约：已存在条目的间隔与开关不因重复播种被 settings 覆盖——这正是把种子从
``CELERY_BEAT_SCHEDULE`` 迁到一次性播种的原因；admin 开关动作落 ``PeriodicTask.enabled``。
"""

import pytest
from django.core.management import call_command
from django_celery_beat.models import IntervalSchedule, PeriodicTask

from core.models import PeriodicTaskCatalog

pytestmark = pytest.mark.django_db


def _seed(**kwargs):
    call_command("seed_periodic_tasks", **kwargs)


def test_seed_creates_periodic_tasks_and_catalog():
    _seed()
    assert PeriodicTask.objects.count() == 8
    assert PeriodicTaskCatalog.objects.count() == 9

    collect = PeriodicTask.objects.get(name="dashboard-collect-zabbix")
    assert collect.task == "ingest.collect_dashboard"
    assert collect.args == '["zabbix"]'
    assert collect.enabled is True
    assert collect.interval.every == 180

    tick = PeriodicTask.objects.get(name="inspection-tick")
    assert tick.interval is None
    assert tick.crontab.minute == "*"

    # 链内任务只进目录，不建调度条目
    assert not PeriodicTask.objects.filter(name="ingest.write_dashboard").exists()
    chain = PeriodicTaskCatalog.objects.get(name="ingest.write_dashboard")
    assert chain.kind == "chain"
    assert chain.enabled is None


def test_seed_is_idempotent_and_preserves_edits():
    """重复播种不还原页面上改过的间隔与开关——调度以 DB 为准。"""
    _seed()
    collect = PeriodicTask.objects.get(name="dashboard-collect-zabbix")
    collect.enabled = False
    collect.save(update_fields=["enabled"])
    collect.interval = IntervalSchedule.objects.create(every=999, period=IntervalSchedule.SECONDS)
    collect.save(update_fields=["interval"])

    _seed()

    collect.refresh_from_db()
    assert collect.enabled is False
    assert collect.interval.every == 999
    assert PeriodicTask.objects.count() == 8


def test_seed_syncs_stale_task_name_and_keeps_toggle():
    """任务迁 app / 改名后旧任务名会 Unknown task：播种始终把 task 名对齐代码清单。"""
    _seed()
    tick = PeriodicTask.objects.get(name="inspection-tick")
    tick.task = "analysis.inspection_tick"
    tick.enabled = False
    tick.save(update_fields=["task", "enabled"])

    _seed()

    tick.refresh_from_db()
    assert tick.task == "ingest.inspection_tick"
    assert tick.enabled is False


def test_seed_update_schedule_resyncs_interval_but_keeps_toggle():
    _seed()
    collect = PeriodicTask.objects.get(name="dashboard-collect-zabbix")
    collect.enabled = False
    collect.save(update_fields=["enabled"])
    collect.interval = IntervalSchedule.objects.create(every=999, period=IntervalSchedule.SECONDS)
    collect.save(update_fields=["interval"])

    _seed(update_schedule=True)

    collect.refresh_from_db()
    assert collect.interval.every == 180
    assert collect.enabled is False


def test_seed_refreshes_catalog_metadata():
    """目录行（分组 / 显示名 / 说明）每次播种都按代码清单 upsert。"""
    _seed()
    row = PeriodicTaskCatalog.objects.get(name="dashboard-link-cache")
    row.display_name = "手工改过的名字"
    row.save(update_fields=["display_name"])

    _seed()

    row.refresh_from_db()
    assert row.display_name == "大屏链路带宽缓存"


def test_catalog_properties_reflect_periodic_task():
    _seed()
    row = PeriodicTaskCatalog.objects.get(name="dashboard-link-cache")
    assert row.enabled is True
    assert row.schedule_display == "每 180 秒"

    PeriodicTask.objects.filter(name=row.name).update(enabled=False)
    row.refresh_from_db()
    assert row.enabled is False


def test_entry_disabled_follows_periodic_task_toggle():
    from core.taskcatalog import entry_disabled

    # 条目缺失（播种未跑）不视为禁用——不拦截启动钩子
    assert entry_disabled("dashboard-link-cache") is False

    _seed()
    assert entry_disabled("dashboard-link-cache") is False

    PeriodicTask.objects.filter(name="dashboard-link-cache").update(enabled=False)
    assert entry_disabled("dashboard-link-cache") is True


def test_prune_crontab_matches_settings():
    _seed()
    prune = PeriodicTask.objects.get(name="inspection-prune")
    assert prune.crontab.hour == "6"
    assert prune.crontab.minute == "40"
    row = PeriodicTaskCatalog.objects.get(name="inspection-prune")
    assert row.schedule_display == "cron(40 6 * * *)"


def test_admin_toggle_writes_periodic_task(admin_client):
    """admin 开关动作直接改 PeriodicTask.enabled；链内任务被跳过。"""
    from django.urls import reverse

    _seed()
    url = reverse("admin:core_periodictaskcatalog_changelist")
    beat_row = PeriodicTaskCatalog.objects.get(name="dashboard-link-cache")
    chain_row = PeriodicTaskCatalog.objects.get(name="ingest.write_dashboard")

    response = admin_client.post(
        url,
        {"action": "disable_tasks", "_selected_action": [str(beat_row.pk), str(chain_row.pk)]},
        follow=True,
    )
    assert response.status_code == 200
    assert PeriodicTask.objects.get(name="dashboard-link-cache").enabled is False
    assert beat_row.enabled is False

    response = admin_client.post(
        url,
        {"action": "enable_tasks", "_selected_action": [str(beat_row.pk)]},
        follow=True,
    )
    assert response.status_code == 200
    assert PeriodicTask.objects.get(name="dashboard-link-cache").enabled is True
