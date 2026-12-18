"""把链路种子文件同步进数据库链路采集目标表（ingest.LinkTarget）。

用法::

    python manage.py migrate_links_to_db                # 默认读 DASHBOARD_LINKS_FILE（conf/links.json）
    python manage.py migrate_links_to_db --file x.csv   # 显式指定种子文件（.json/.yaml/.yml/.csv）

格式按扩展名识别，也可用 ``--format`` 显式指定；CSV 的表头即字段名
（``scope`` / ``subject`` / ``label`` / ``link_type`` / ``host`` / ``ifname`` / ``enabled``）。

按自然键全量同步（upsert + 删除库里多余行），幂等可重复执行；之后链路配置以数据库为唯一权威源，
文件只作种子 / 测试夹具（不入库、可以不存在——默认种子缺失时跳过并提示，显式 ``--file`` 缺失才报错）。
面板与 scope 分组由前端声明，不进种子文件。
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ingest.collectors.link_config import LinkConfigError, config_path, load_links_config
from ingest.models import LinkTarget


class Command(BaseCommand):
    help = "把链路种子文件（JSON/YAML/CSV）同步进数据库链路采集目标表（upsert + 删除多余行，幂等）"

    def add_arguments(self, parser):
        parser.add_argument("--file", type=Path, help="种子文件路径（默认 DASHBOARD_LINKS_FILE 指向的 conf/links.json）")
        parser.add_argument("--format", choices=("json", "yaml", "csv"), help="显式指定文件格式（默认按扩展名识别 .json/.yaml/.yml/.csv）")

    def handle(self, *args, **options):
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

        with transaction.atomic():
            n_targets, n_enabled = _sync_targets(config)

        self.stdout.write(f"同步完成：链路 {n_targets}（启用 {n_enabled}）—— 来源 {file}")


def _sync_targets(config) -> tuple[int, int]:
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
