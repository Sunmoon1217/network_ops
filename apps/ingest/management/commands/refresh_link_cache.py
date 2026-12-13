"""刷新大屏链路带宽 Redis 缓存（不落库）。

调度条目 ``dashboard-link-cache`` 被禁用时默认跳过刷新（beat 启动钩子与周期调度
遵守同一开关）；``--check`` 只校验配置、不受开关影响；``--force`` 强制刷新。

用法::

    python manage.py refresh_link_cache            # 立即采集并写缓存
    python manage.py refresh_link_cache --check    # 只校验数据库链路配置结构与启用项，不访问 Zabbix / Redis
    python manage.py refresh_link_cache --force    # 忽略调度条目开关强制刷新
"""

from django.core.management.base import BaseCommand, CommandError

from core.taskcatalog import entry_disabled
from ingest.collectors import link_cache
from ingest.collectors.link_config import LinkConfigError, load_links_config


class Command(BaseCommand):
    help = "采集链路带宽历史并刷新 Redis 缓存（--check 只校验数据库链路配置；调度条目禁用时跳过，--force 强制）"

    def add_arguments(self, parser):
        parser.add_argument("--check", action="store_true", help="只校验配置结构与启用项，不访问 Zabbix / Redis")
        parser.add_argument("--force", action="store_true", help="忽略调度条目 dashboard-link-cache 的禁用开关，强制刷新")

    def handle(self, *args, **options):
        try:
            config = load_links_config()
        except LinkConfigError as exc:
            raise CommandError(str(exc)) from exc

        enabled = config.enabled_targets()
        placeholders = [target for target in enabled if target.ifname == "ifname"]
        self.stdout.write("配置: 数据库（ingest 链路采集目标表）")
        self.stdout.write(f"链路: {len(config.targets)}（启用 {len(enabled)}）")
        if placeholders:
            self.stdout.write(self.style.WARNING(f"提示: {len(placeholders)} 条链路的 ifname 仍是占位值，采集不到带宽数据"))

        if options["check"]:
            self.stdout.write(self.style.SUCCESS("配置校验通过"))
            return

        if not options["force"] and entry_disabled("dashboard-link-cache"):
            self.stdout.write(self.style.WARNING("调度条目 dashboard-link-cache 已禁用，跳过刷新（--force 强制执行）"))
            return

        try:
            summary = link_cache.refresh_link_cache(config)
        except Exception as exc:
            raise CommandError(f"刷新链路缓存失败: {exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"缓存已刷新: {summary}"))
