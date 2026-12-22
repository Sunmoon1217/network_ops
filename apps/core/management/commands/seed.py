"""播种数据库默认值：系统配置 / 外部连接 / 周期任务，幂等且不覆盖已有值。

    python manage.py seed                       # 全部（config + integrations + periodic）
    python manage.py seed config                # 只播种 core.ConfigSetting
    python manage.py seed integrations          # 外部连接配置 + 默认凭证 + 巡检配置单例
    python manage.py seed periodic              # beat 周期任务与任务目录
    python manage.py seed periodic --update-schedule   # 同时把周期刷回 settings 当前值
    python manage.py seed all --dry-run         # 只统计，不写库

``config`` 走 ``core.config.sync_configs``（startup 行刷新启动快照，runtime 行首次播种）；
``integrations`` / ``periodic`` 的规则分别见 ``core.IntegrationConfig`` 与
``core.taskcatalog``。已有行一律不动，保护后台修改。
"""

import json

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django_celery_beat.models import CrontabSchedule, IntervalSchedule, PeriodicTask

from core.config import sync_configs
from core.models import IntegrationCredential, PeriodicTaskCatalog
from core.taskcatalog import CatalogEntry, entries

#: 外部连接的 (system, instance) 播种清单：库名/账号以外的字段全部取旧代码默认值（空 = 未配置）
_INTEGRATION_SEEDS = [
    # (system, instance, 凭证名)。zabbix / dify / aliyun 各带一条默认凭证（值留空，admin 填）；
    # autotask 无凭据（内网服务免认证）
    ("zabbix", "default", "默认凭证"),
    ("aliyun", "prod", "生产账号"),
    ("aliyun", "test", "测试账号"),
    ("autotask", "default", ""),
    ("dify", "default", "默认凭证"),
]

#: dify 实例的扩展参数默认值（原 DIFY_* 环境变量的非凭据项）
_DIFY_PARAMS = {
    "dataset_id": "",
    "indexing_technique": "high_quality",
    "process_mode": "automatic",
    "segment_separator": "\n",
    "segment_max_tokens": 500,
}

_TARGETS = ("config", "integrations", "periodic")


class Command(BaseCommand):
    help = "播种数据库默认值（系统配置 / 外部连接 / 周期任务；幂等，只建缺失行）"

    def add_arguments(self, parser):
        parser.add_argument("targets", nargs="*", metavar="target", help="config / integrations / periodic / all（默认 all）")
        parser.add_argument("--dry-run", action="store_true", help="只统计，不写库")
        parser.add_argument("--update-schedule", action="store_true", help="periodic 已存在条目的周期刷回 settings 当前值（开关不动）")

    def handle(self, *args, **options):
        targets = self._pick_targets(options["targets"])
        if options["update_schedule"] and "periodic" not in targets:
            raise CommandError("--update-schedule 只对 periodic 有意义")
        dry_run = options["dry_run"]
        prefix = "[dry-run] " if dry_run else ""

        with transaction.atomic():
            if "config" in targets:
                self._seed_config(dry_run, prefix)
            if "integrations" in targets:
                self._seed_integrations(prefix)
            if "periodic" in targets:
                self._seed_periodic(options["update_schedule"], prefix)
            if dry_run:
                transaction.set_rollback(True)

    @staticmethod
    def _pick_targets(raw: list[str]) -> list[str]:
        """把 ``all`` 展开成实际目标，并按固定顺序去重。"""
        targets = raw or ["all"]
        unknown = [target for target in targets if target not in (*_TARGETS, "all")]
        if unknown:
            raise CommandError(f"未知播种目标: {', '.join(unknown)}（可选 {' / '.join(_TARGETS)} / all）")
        if "all" in targets:
            return list(_TARGETS)
        return [target for target in _TARGETS if target in targets]

    def _seed_config(self, dry_run: bool, prefix: str) -> None:
        counts = sync_configs(dry_run=dry_run)
        self.stdout.write(f"{prefix}系统配置：新建 {counts['created']}，更新 {counts['updated']}，未变 {counts['unchanged']}")

    def _seed_integrations(self, prefix: str) -> None:
        created = 0
        for system, instance, cred_name in _INTEGRATION_SEEDS:
            row, was_created = self._config_model().objects.get_or_create(
                system=system,
                instance=instance,
                defaults={"timeout": 30, "params": _DIFY_PARAMS if system == "dify" else {}},
            )
            created += int(was_created)
            if cred_name:
                _, was_created = IntegrationCredential.objects.get_or_create(
                    config=row,
                    name=cred_name,
                    defaults={"auth_type": "none", "is_default": True},
                )
                created += int(was_created)

        # 经 app registry 取模型，避免 core → ingest 的模块级依赖。
        _, was_created = apps.get_model("operator", "InspectionConfig").objects.get_or_create(pk=1)
        created += int(was_created)
        self.stdout.write(f"{prefix}外部连接配置：新建 {created} 行")

    def _seed_periodic(self, update_schedule: bool, prefix: str) -> None:
        created = 0
        rescheduled = 0
        for entry in entries():
            if entry.kind == "beat":
                _, was_created, rescheduled_n = self._seed_periodic_task(entry, update_schedule)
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
        self.stdout.write(f"{prefix}周期任务：目录 {PeriodicTaskCatalog.objects.count()} 条；新建调度 {created} 条，重刷周期 {rescheduled} 条（开关状态一律不动）")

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

    @staticmethod
    def _config_model():
        from core.models import IntegrationConfig

        return IntegrationConfig
