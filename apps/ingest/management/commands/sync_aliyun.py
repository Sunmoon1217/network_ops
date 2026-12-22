"""同步阿里云资源：``slb`` 配置行（实例 / 监听 / 修饰对象 / 服务器组 / 后端）与 ``vpc`` 路由表缓存。

    python manage.py sync_aliyun slb                   # 投递入口任务（不阻塞）
    python manage.py sync_aliyun slb --sync            # 本进程同步跑完整条链
    python manage.py sync_aliyun slb --account prod/主账号 --prune
    python manage.py sync_aliyun slb --dry-run          # 只采集与试算（隐含 --sync，不写库）
    python manage.py sync_aliyun slb --force            # 忽略调度条目禁用开关
    python manage.py sync_aliyun vpc                   # 采集路由表并落库
    python manage.py sync_aliyun vpc --account test --prune --dry-run

``slb`` 的 beat 周期条目是 ``aliyun-slb-sync``（禁用时默认跳过，``--force`` 强制）；
``vpc`` 在本进程同步执行。``--prune`` 默认关闭，开启后按账号范围删（不会跨账号误删）。
链路与字段映射见 handbook/assets.md「云资源缓存」与「云平台 SLB」。
"""

from typing import Any, cast

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from assets.services.cloud_vpc import apply_aliyun_route_tables
from core.taskcatalog import entry_disabled
from ingest.collectors.aliyun.vpc import collect_route_tables
from netops.observability import collect_stage


class Command(BaseCommand):
    help = "同步阿里云资源：slb（默认投递，--sync 本进程执行）或 vpc（本进程采集落库）"

    def add_arguments(self, parser):
        parser.add_argument("target", choices=("slb", "vpc"), help="同步对象：slb 或 vpc")
        parser.add_argument("--account", help="账号：slb 用 云/账号（如 prod/主账号）或云名；vpc 用账号名；缺省取默认")
        parser.add_argument("--prune", action="store_true", help="删除本次未出现的资源（默认不删）")
        parser.add_argument("--dry-run", action="store_true", help="只采集与试算，不写库（slb 隐含 --sync）")
        parser.add_argument("--sync", action="store_true", help="slb 在本进程同步执行完整链（不走 worker）")
        parser.add_argument("--force", action="store_true", help="slb 忽略调度条目 aliyun-slb-sync 的禁用开关")

    def handle(self, *args, **options):
        if options["target"] == "slb":
            self._slb(options)
        else:
            self._vpc(options)

    def _slb(self, options) -> None:
        account = options.get("account")
        prune = options["prune"]

        if not options["force"] and entry_disabled("aliyun-slb-sync"):
            raise CommandError("调度条目 aliyun-slb-sync 已禁用，跳过（--force 强制执行）")

        # dry-run 只在本进程有意义：隐含 --sync
        if options["dry_run"]:
            options["sync"] = True

        try:
            if options["sync"]:
                from ingest.services.slb_sync import run_sync

                result = run_sync(account=account, prune=prune, dry_run=options["dry_run"])
                if options["dry_run"]:
                    self.stdout.write(f"[dry-run] 账号 {result['accounts']} 个，采集到 {result['instances']} 个实例 / {result['listeners']} 个监听，未写库")
                    return
                self.stdout.write(
                    self.style.SUCCESS(
                        f"阿里云 SLB 同步完成：账号 {result['accounts']} 个，实例 {result['instances']} 个"
                        f"（新增 {result['created']}，更新 {result['updated']}，删除 {result['deleted']}），监听 {result['listeners']} 个"
                    )
                )
            else:
                from ingest.tasks import sync_aliyun_slb

                async_result = cast(Any, sync_aliyun_slb).delay(account, prune)
                self.stdout.write(f"已投递入口任务 {async_result.id}（入口只拆发：逐账号投实例 / 证书 / ACL 清单任务）")
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError(f"阿里云 SLB 同步失败: {exc}") from exc

    def _vpc(self, options) -> None:
        if options["sync"] or options["force"]:
            self.stdout.write(self.style.NOTICE("vpc 在本进程同步执行，--sync / --force 无额外作用"))
        try:
            tables = collect_route_tables(options.get("account"))
        except Exception as exc:
            raise CommandError(f"阿里云 VPC 路由表采集失败: {exc}") from exc

        with transaction.atomic():
            with collect_stage("阿里云 VPC 路由表落库", prune=options["prune"], dry_run=options["dry_run"]) as stage:
                stats = apply_aliyun_route_tables(tables, prune=options["prune"])
                stage.extra.update({"route_tables": len(tables), "created": stats.created, "updated": stats.updated, "deleted": stats.deleted})
                stage.ok += 1
            if options["dry_run"]:
                transaction.set_rollback(True)
                self.stdout.write(f"[dry-run] 采集到 {len(tables)} 张路由表，未写库")
                return

        self.stdout.write(self.style.SUCCESS(f"阿里云 VPC 路由表同步完成：{len(tables)} 张，新增 {stats.created}，更新 {stats.updated}，删除 {stats.deleted}"))
