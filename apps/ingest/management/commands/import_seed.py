"""把种子文件导入数据库：``links``（大屏链路采集目标）与 ``inspection``（巡检目标）。

    python manage.py import_seed links                          # 默认读 DASHBOARD_LINKS_FILE（conf/links.json）
    python manage.py import_seed links --file x.csv             # 显式种子文件（.json/.yaml/.yml/.csv）
    python manage.py import_seed links --dry-run                # 只统计，不写库
    python manage.py import_seed inspection                         # 默认读 INSPECTION_SEED_FILE（conf/inspection.csv，缺失跳过）
    python manage.py import_seed inspection --file targets.csv      # 显式种子文件，增量 upsert
    python manage.py import_seed inspection --file targets.json --prune   # 文件即权威，删多余行

``links`` 按自然键**全量同步**（upsert + 删库里多余行，幂等），``--prune`` 无额外作用；
默认种子文件缺失时跳过并提示，显式 ``--file`` 缺失才报错（inspection 同款规则）。
``inspection`` 默认只新增与更新，``--prune`` 才删除库里多出来的行（连带级联删该目标的历史明细与日统计）。

格式按扩展名识别，也可用 ``--format`` 显式指定；CSV 的表头即字段名（links：
``scope`` / ``subject`` / ``label`` / ``link_type`` / ``host`` / ``ifname`` / ``enabled``；
inspection：``topic`` / ``host_param`` / ``item_param`` / ``enabled``）。
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ingest.collectors.link_config import LinkConfigError, config_path, load_links_config
from ingest.inspection_import import InspectionImportError, load_inspection_targets, sync_inspection_targets
from ingest.models import LinkTarget


class Command(BaseCommand):
    help = "把种子文件（JSON/YAML/CSV）导入数据库：links 全量同步链路目标，inspection 导入巡检目标"

    def add_arguments(self, parser):
        parser.add_argument("kind", choices=("links", "inspection"), help="导入对象：links（大屏链路目标）或 inspection（巡检目标）")
        parser.add_argument("--file", type=Path, help="种子文件路径（links 默认 DASHBOARD_LINKS_FILE；inspection 默认 INSPECTION_SEED_FILE）")
        parser.add_argument("--format", choices=("json", "yaml", "csv"), help="显式指定文件格式（默认按扩展名识别）")
        parser.add_argument("--prune", action="store_true", help="inspection 删除文件里没有的目标；links 始终全量同步，本参数无额外作用")
        parser.add_argument("--dry-run", action="store_true", help="只校验与统计，不写库")

    def handle(self, *args, **options):
        if options["kind"] == "links":
            self._links(options)
        else:
            self._inspection(options)

    def _links(self, options) -> None:
        if options["prune"]:
            self.stdout.write(self.style.NOTICE("links 始终全量同步，--prune 无额外作用"))
        file = options["file"] or config_path()
        if not file.exists():
            if options["file"]:
                raise CommandError(f"种子文件不存在: {file}")
            self.stdout.write(self.style.WARNING(f"种子文件不存在: {file} —— 跳过同步，链路配置以数据库为准（admin 可维护）"))
            return
        try:
            config = load_links_config(file, file_format=options["format"])
        except LinkConfigError as exc:
            raise CommandError(str(exc)) from exc

        prefix = "[dry-run] " if options["dry_run"] else ""
        with transaction.atomic():
            n_targets, n_enabled = _sync_targets(config)
            if options["dry_run"]:
                transaction.set_rollback(True)
        self.stdout.write(f"{prefix}链路同步完成：{n_targets}（启用 {n_enabled}）—— 来源 {file}")

    def _inspection(self, options) -> None:
        if options["file"] is not None:
            file = options["file"]
            if not file.exists():
                raise CommandError(f"种子文件不存在: {file}")
        else:
            file = _inspection_seed_path()
            if not file.exists():
                self.stdout.write(self.style.WARNING(f"种子文件不存在: {file} —— 跳过导入，巡检目标以数据库为准（admin 可维护）"))
                return
        try:
            rows = load_inspection_targets(file, file_format=options["format"])
        except InspectionImportError as exc:
            raise CommandError(str(exc)) from exc

        if options["dry_run"]:
            stats = sync_inspection_targets(rows, prune=options["prune"], dry_run=True)
        else:
            with transaction.atomic():
                stats = sync_inspection_targets(rows, prune=options["prune"])

        prefix = "[dry-run] " if options["dry_run"] else ""
        self.stdout.write(f"{prefix}巡检目标同步完成：新增 {stats['created']}、更新 {stats['updated']}、未变 {stats['unchanged']}、删除 {stats['pruned']} —— 来源 {file}")
        if stats["pruned"] and options["dry_run"]:
            self.stdout.write(self.style.WARNING("删除会连带级联清掉这些目标的历史明细与日统计"))
        if not options["prune"]:
            self.stdout.write(self.style.NOTICE("库里文件里没有的目标保持不动（要按文件收敛请加 --prune）"))


def _inspection_seed_path() -> Path:
    """巡检目标默认种子文件路径：INSPECTION_SEED_FILE 由 settings 注入（相对路径按 BASE_DIR 解析）。"""
    path = Path(settings.INSPECTION_SEED_FILE)
    return path if path.is_absolute() else settings.BASE_DIR / path


def _sync_targets(config) -> tuple[int, int]:
    """按自然键全量同步链路目标，返回 (目标数, 启用数)。"""
    rows = {(row.link_group, row.link_name): row for row in LinkTarget.objects.all()}
    for target in config.targets:
        row = rows.pop((target.scope, target.subject), None)
        values = {"label": target.label, "link_type": target.link_type, "host": target.host, "ifname": target.ifname, "enabled": target.enabled}
        if row is None:
            LinkTarget.objects.create(link_group=target.scope, link_name=target.subject, **values)
        elif any(getattr(row, field) != value for field, value in values.items()):
            for field, value in values.items():
                setattr(row, field, value)
            row.save(update_fields=list(values))
    for row in rows.values():
        row.delete()
    return len(config.targets), len(config.enabled_targets())
