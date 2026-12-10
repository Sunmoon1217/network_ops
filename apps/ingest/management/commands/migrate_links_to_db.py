"""把 ``conf/links.json`` 同步进数据库三张链路配置表（ingest.LinkScope / LinkPanel / LinkTarget）。

用法::

    python manage.py migrate_links_to_db               # 默认读 DASHBOARD_LINKS_FILE（conf/links.json）
    python manage.py migrate_links_to_db --file x.json # 显式指定种子文件

按自然键全量同步（upsert + 删除库里多余行），幂等可重复执行；之后链路配置以数据库为唯一权威源，
文件只作种子 / 测试夹具。
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ingest.collectors.link_config import LinkConfigError, config_path, load_links_config
from ingest.models import LinkPanel, LinkScope, LinkTarget


class Command(BaseCommand):
    help = "把 conf/links.json 同步进数据库链路配置表（upsert + 删除多余行，幂等）"

    def add_arguments(self, parser):
        parser.add_argument("--file", type=Path, help="种子文件路径（默认 DASHBOARD_LINKS_FILE 指向的 conf/links.json）")

    def handle(self, *args, **options):
        file = options["file"] or config_path()
        try:
            config = load_links_config(file)
        except LinkConfigError as exc:
            raise CommandError(str(exc)) from exc

        with transaction.atomic():
            n_scopes = _sync_scopes(config)
            n_panels = _sync_panels(config)
            n_targets, n_enabled = _sync_targets(config)

        self.stdout.write(f"同步完成：分组 {n_scopes} · 面板 {n_panels} · 链路 {n_targets}（启用 {n_enabled}）—— 来源 {file}")


def _sync_scopes(config) -> int:
    rows = {row.group: row for row in LinkScope.objects.all()}
    for slug, label in config.scopes.items():
        row = rows.pop(slug, None)
        if row is None:
            LinkScope.objects.create(group=slug, label=label)
        elif row.label != label:
            row.label = label
            row.save(update_fields=["label"])
    for row in rows.values():
        row.delete()
    return len(config.scopes)


def _sync_panels(config) -> int:
    rows = {row.panel_id: row for row in LinkPanel.objects.all()}
    for panel in config.panels:
        row = rows.pop(panel.id, None)
        values = {"label": panel.label, "scopes": list(panel.scopes)}
        if row is None:
            LinkPanel.objects.create(panel_id=panel.id, **values)
        elif row.label != panel.label or row.scopes != list(panel.scopes):
            for field, value in values.items():
                setattr(row, field, value)
            row.save(update_fields=list(values))
    for row in rows.values():
        row.delete()
    return len(config.panels)


def _sync_targets(config) -> tuple[int, int]:
    rows = {(row.link_group, row.link_name): row for row in LinkTarget.objects.all()}
    for target in config.targets:
        row = rows.pop((target.scope, target.subject), None)
        values = {"label": target.label, "host": target.host, "ifname": target.ifname, "enabled": target.enabled}
        if row is None:
            LinkTarget.objects.create(link_group=target.scope, link_name=target.subject, **values)
        elif any(getattr(row, field) != value for field, value in values.items()):
            for field, value in values.items():
                setattr(row, field, value)
            row.save(update_fields=list(values))
    for row in rows.values():
        row.delete()
    return len(config.targets), len(config.enabled_targets())
