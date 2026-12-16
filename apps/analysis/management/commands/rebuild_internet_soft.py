"""手动重建软资产大表快照：与 beat 周期条目 internet-soft-rebuild 跑同一条链路。"""

from django.core.management.base import BaseCommand

from analysis.internet_soft import rebuild_internet_soft


class Command(BaseCommand):
    help = "全量解析域名资产链路，重建软资产大表快照（analysis.InternetSoftRow）"

    def handle(self, *args, **options):
        count = rebuild_internet_soft()
        self.stdout.write(self.style.SUCCESS(f"软资产大表快照已重建: {count} 行"))
