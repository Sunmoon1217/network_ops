"""同步阿里云 VPC 路由表到资产缓存。

    python manage.py sync_aliyun_vpc                 # 采集并落库
    python manage.py sync_aliyun_vpc --account test  # 指定账号
    python manage.py sync_aliyun_vpc --prune         # 删掉本次未出现的路由表
    python manage.py sync_aliyun_vpc --dry-run       # 只采集与试算，不写库

prune 默认关闭：同一张表可能装着多账号 / 多地域资源，按「没出现」删会跨账号误删。
链路与字段映射见 handbook/assets.md「云资源缓存」。
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from assets.services.cloud_vpc import apply_aliyun_route_tables
from ingest.collectors.aliyun.vpc import collect_route_tables
from netops.observability import collect_stage


class Command(BaseCommand):
    help = "采集阿里云 VPC 路由表到资产缓存"

    def add_arguments(self, parser):
        parser.add_argument("--account", help="阿里云账号名（默认取第一个凭据齐全的账号）")
        parser.add_argument("--prune", action="store_true", help="删除本次未出现的路由表（默认不删）")
        parser.add_argument("--dry-run", action="store_true", help="只采集与试算，不写库")

    def handle(self, *args, **options):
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
