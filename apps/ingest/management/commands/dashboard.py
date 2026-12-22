"""大屏供数刷新：``collect`` 采集落库链，``links`` 刷新链路带宽缓存。

    python manage.py dashboard collect                 # 投递 zabbix + autotask 两个源（不阻塞）
    python manage.py dashboard collect autotask        # 只投一个源
    python manage.py dashboard collect zabbix --sync   # 本进程同步采集（写库仍投给 worker）
    python manage.py dashboard collect --force         # 忽略调度条目开关强制执行
    python manage.py dashboard links                   # 立即采集并写链路缓存
    python manage.py dashboard links --check           # 只校验数据库链路配置，不访问 Zabbix / Redis
    python manage.py dashboard links --force           # 忽略调度条目 dashboard-link-cache 的开关

``collect`` 对应 `dashboard-collect-<source>` 条目，``links`` 对应 `dashboard-link-cache`；
条目禁用时默认跳过，``--force`` 强制执行。`collect` 两种模式都需要 broker（Redis）可达。
"""

from typing import Any, cast

from django.core.management.base import BaseCommand, CommandError

from core.taskcatalog import entry_disabled
from ingest.collectors import link_cache
from ingest.collectors.link_config import LinkConfigError, load_links_config

# 与 collectors/dashboard.py:collect() 的分支一一对应
SOURCES = ("zabbix", "autotask")


class Command(BaseCommand):
    help = "大屏供数刷新：collect 投递/执行采集，links 刷新链路带宽缓存；调度条目禁用时跳过（--force 强制）"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("collect", "links"), help="collect（采集落库链）或 links（链路带宽缓存）")
        parser.add_argument("sources", nargs="*", metavar="source", help=f"collect 的数据源，可选 {' / '.join(SOURCES)}；省略 = 全部")
        parser.add_argument("--sync", action="store_true", help="collect 在本进程同步采集（不走 worker；写库仍投递给 worker）")
        parser.add_argument("--check", action="store_true", help="links 只校验配置结构与启用项，不访问 Zabbix / Redis")
        parser.add_argument("--force", action="store_true", help="忽略对应调度条目的禁用开关，强制执行")

    def handle(self, *args, **options):
        if options["action"] == "links":
            if options["sources"]:
                raise CommandError("links 不接受数据源")
            self._links(options)
        else:
            if options["check"]:
                raise CommandError("--check 只用于 links")
            self._collect(options)

    def _collect(self, options) -> None:
        from ingest.tasks import collect_dashboard

        sources = list(options["sources"]) or list(SOURCES)
        unknown = [source for source in sources if source not in SOURCES]
        if unknown:
            raise CommandError(f"未知数据源: {', '.join(unknown)}（可选 {' / '.join(SOURCES)}）")

        for source in sources:
            entry = f"dashboard-collect-{source}"
            if not options["force"] and entry_disabled(entry):
                self.stdout.write(self.style.WARNING(f"{source}: 调度条目 {entry} 已禁用，跳过（--force 强制执行）"))
                continue
            try:
                if options["sync"]:
                    result = collect_dashboard(source)
                    run = result["run"]
                    self.stdout.write(self.style.SUCCESS(f"{source}: 同步采集完成 run={run['status']} metrics={result['metrics']} cases={result['cases']}"))
                    if run["status"] != "success":
                        raise CommandError(f"{source} 采集失败: {run['error']}")
                else:
                    async_result = cast(Any, collect_dashboard).delay(source)
                    self.stdout.write(f"{source}: 已投递 {async_result.id}")
            except CommandError:
                raise
            except Exception as exc:
                raise CommandError(f"{source} 采集投递失败: {exc}") from exc

    def _links(self, options) -> None:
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
