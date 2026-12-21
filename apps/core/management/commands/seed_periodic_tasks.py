"""播种 beat 周期任务与任务目录：替代原 settings.CELERY_BEAT_SCHEDULE 的种子职责。

- ``PeriodicTask`` 只在**缺失**时创建（周期取 settings 旋钮）；已存在的条目只在
  ``task`` 名与清单不一致时同步任务名（任务迁 app / 改名后旧任务名会 Unknown task），
  周期与开关仍以 DB 为准，重复执行不会覆盖页面上改过的间隔与开关；
- ``--update-schedule`` 把已存在条目的周期刷回 settings 当前值（调整环境旋钮后用，
  开关状态仍不动）；
- 目录行（分组 / 显示名 / 说明）每次执行都按 ``core.taskcatalog`` 清单 upsert。
"""

import json

from django.core.management.base import BaseCommand
from django_celery_beat.models import CrontabSchedule, IntervalSchedule, PeriodicTask

from core.models import PeriodicTaskCatalog
from core.taskcatalog import CatalogEntry, entries


class Command(BaseCommand):
    help = "播种 beat 周期任务与任务目录（幂等；已存在的调度条目默认不覆盖）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--update-schedule",
            action="store_true",
            help="把已存在条目的周期刷回 settings 当前值（开关状态不受影响）",
        )

    def handle(self, *args, **options):
        created = 0
        rescheduled = 0
        for entry in entries():
            if entry.kind == "beat":
                _, was_created, rescheduled_n = self._seed_periodic_task(entry, options["update_schedule"])
                created += int(was_created)
                rescheduled += rescheduled_n
            PeriodicTaskCatalog.objects.update_or_create(
                name=entry.name,
                defaults={
                    "task": entry.task,
                    "display_name": entry.display_name,
                    "group": entry.group,
                    "kind": entry.kind,
                    "description": entry.description,
                },
            )
        self.stdout.write(f"播种完成：目录 {PeriodicTaskCatalog.objects.count()} 条；新建调度 {created} 条，重刷周期 {rescheduled} 条（开关状态一律不动）。")

    def _seed_periodic_task(self, entry: CatalogEntry, update_schedule: bool) -> tuple[PeriodicTask, bool, int]:
        """补缺或按需重刷一条 ``PeriodicTask``；返回 (条目, 是否新建, 是否重刷了周期)。"""
        pt = PeriodicTask.objects.filter(name=entry.name).first()
        if pt is None:
            pt = PeriodicTask.objects.create(
                name=entry.name,
                task=entry.task,
                interval=self._interval_for(entry),
                crontab=self._crontab_for(entry),
                args=json.dumps(list(entry.args)),
                enabled=True,
                description=entry.description,
            )
            return pt, True, 0
        if pt.task != entry.task:
            pt.task = entry.task
            pt.save(update_fields=["task"])
        if update_schedule:
            pt.interval = self._interval_for(entry)
            pt.crontab = self._crontab_for(entry)
            pt.save(update_fields=["interval", "crontab"])
            return pt, False, 1
        return pt, False, 0

    def _interval_for(self, entry: CatalogEntry) -> IntervalSchedule | None:
        """区间型条目取（或建）周期对象；非区间条目返回 ``None``。"""
        if entry.interval_seconds is None:
            return None
        lookup = {"every": entry.interval_seconds, "period": IntervalSchedule.SECONDS}
        return IntervalSchedule.objects.filter(**lookup).first() or IntervalSchedule.objects.create(**lookup)

    def _crontab_for(self, entry: CatalogEntry) -> CrontabSchedule | None:
        """crontab 型条目取（或建）周期对象；区间条目返回 ``None``。"""
        if entry.interval_seconds is not None:
            return None
        lookup = {
            "minute": entry.crontab.get("minute", "*"),
            "hour": entry.crontab.get("hour", "*"),
            "day_of_week": "*",
            "day_of_month": "*",
            "month_of_year": "*",
        }
        return CrontabSchedule.objects.filter(**lookup).first() or CrontabSchedule.objects.create(**lookup)
