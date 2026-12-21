"""把系统配置默认值与环境变量覆盖写入数据库（core.ConfigSetting）。

规则见 ``core.config.sync_configs``：startup 行刷新启动快照镜像；runtime 行首次播种
（env 显式值覆盖代码默认），已有行不覆盖以保护后台修改。migrate 之后 / 进程启动前调用。
"""

from django.core.management.base import BaseCommand

from core.config import sync_configs


class Command(BaseCommand):
    help = "同步系统配置到数据库：默认值播种 + env 覆盖插入（幂等）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="只计算数量，不写库")

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        counts = sync_configs(dry_run=dry_run)
        prefix = "（dry-run）" if dry_run else ""
        self.stdout.write(f"系统配置同步完成{prefix}：新建 {counts['created']}，更新 {counts['updated']}，未变 {counts['unchanged']}")
