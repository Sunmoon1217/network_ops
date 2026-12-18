"""从文件导入巡检目标（ingest.InspectionTarget）。

用法::

    python manage.py import_inspection_targets --file targets.csv            # 增量 upsert
    python manage.py import_inspection_targets --file targets.yaml --dry-run # 只校验不写库
    python manage.py import_inspection_targets --file targets.json --prune   # 文件即权威，删多余行

格式按扩展名识别（.json / .yaml / .yml / .csv），也可用 ``--format`` 显式指定；CSV 的表头
即字段名（``topic`` / ``host_param`` / ``item_param`` / ``enabled``）。默认只新增与更新，
``--prune`` 才删除库里多出来的行（连带级联删该目标的历史明细与日统计）。
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ingest.inspection_import import InspectionImportError, load_inspection_targets, sync_inspection_targets


class Command(BaseCommand):
    help = "从 JSON/YAML/CSV 导入巡检目标（默认增量 upsert，--prune 才删除库里多余行）"

    def add_arguments(self, parser):
        parser.add_argument("--file", type=Path, required=True, help="目标清单文件（.json/.yaml/.yml/.csv）")
        parser.add_argument("--format", choices=("json", "yaml", "csv"), help="显式指定文件格式（默认按扩展名识别）")
        parser.add_argument("--prune", action="store_true", help="删除文件里没有的目标（连带其历史明细与日统计）")
        parser.add_argument("--dry-run", action="store_true", help="只校验与统计，不写库")

    def handle(self, *args, **options):
        try:
            rows = load_inspection_targets(options["file"], file_format=options["format"])
        except InspectionImportError as exc:
            raise CommandError(str(exc)) from exc

        if options["dry_run"]:
            stats = sync_inspection_targets(rows, prune=options["prune"], dry_run=True)
        else:
            with transaction.atomic():
                stats = sync_inspection_targets(rows, prune=options["prune"])

        prefix = "[dry-run] " if options["dry_run"] else ""
        self.stdout.write(
            f"{prefix}巡检目标同步完成：新增 {stats['created']}、更新 {stats['updated']}、未变 {stats['unchanged']}、删除 {stats['pruned']} —— 来源 {options['file']}"
        )
        if stats["pruned"] and options["dry_run"]:
            self.stdout.write(self.style.WARNING("删除会连带级联清掉这些目标的历史明细与日统计"))
        if not options["prune"]:
            self.stdout.write(self.style.NOTICE("库里文件里没有的目标保持不动（要按文件收敛请加 --prune）"))
