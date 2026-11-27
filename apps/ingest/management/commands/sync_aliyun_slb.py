"""同步阿里云 SLB 配置行（实例 / 监听 / 服务器组 / 后端），并刷新负载均衡软资产。

    python manage.py sync_aliyun_slb                 # 采集并落库，随后刷新软资产
    python manage.py sync_aliyun_slb --account test  # 指定账号
    python manage.py sync_aliyun_slb --prune         # 删掉本次未出现的实例
    python manage.py sync_aliyun_slb --dry-run       # 只采集与试算，不写库

prune 默认关闭：同一张表可能装着多账号 / 多地域资源，按「没出现」删会跨账号误删。
链路与字段映射见 handbook/assets.md「云平台 SLB」。
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from configs.services.cloud_lb import apply_aliyun_slb
from ingest.collectors.aliyun.slb import collect_slb


class Command(BaseCommand):
    help = "采集阿里云 SLB 到配置行，并刷新负载均衡软资产"

    def add_arguments(self, parser):
        parser.add_argument("--account", help="阿里云账号名（默认取第一个凭据齐全的账号）")
        parser.add_argument("--prune", action="store_true", help="删除本次未出现的实例（默认不删）")
        parser.add_argument("--dry-run", action="store_true", help="只采集与试算，不写库")

    def handle(self, *args, **options):
        try:
            instances = collect_slb(options.get("account"))
        except Exception as exc:
            raise CommandError(f"阿里云 SLB 采集失败: {exc}") from exc

        with transaction.atomic():
            stats = apply_aliyun_slb(instances, prune=options["prune"])
            if options["dry_run"]:
                transaction.set_rollback(True)
                self.stdout.write(f"[dry-run] 采集到 {len(instances)} 个实例，未写库")
                return

            from configs.signals import request_soft_asset_sync

            request_soft_asset_sync(reason="sync_aliyun_slb")

        self.stdout.write(self.style.SUCCESS(f"阿里云 SLB 同步完成：实例 {len(instances)} 个，新增 {stats.created}，更新 {stats.updated}，删除 {stats.deleted}"))
