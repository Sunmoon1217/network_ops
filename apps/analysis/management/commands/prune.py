"""清理维护：``access-flows``（访问流空流回收）。

    manage.py prune access-flows                          # 默认（冷却 7 天、每批 5000、最多 200 批）
    manage.py prune access-flows --days 30 --batch-size 2000 --max-batches 50

与 beat 周期条目 ``accessflow-prune`` 跑同一个 ``prune_orphan_flows``；纯 SQL 分批删
``has_hit=False``、无命中且早于冷却期的 ``AccessFlow`` 行。
"""

from django.core.management.base import BaseCommand

from analysis.flow_prune import prune_orphan_flows


class Command(BaseCommand):
    help = "清理派生数据：access-flows（访问流空流回收）"

    def add_arguments(self, parser):
        parser.add_argument("target", choices=("access-flows",), help="清理对象：access-flows")
        parser.add_argument("--days", type=int, default=None, help="冷却天数（只删早于该天数创建的流，默认 7）")
        parser.add_argument("--batch-size", type=int, default=None, help="每批删除流数（默认 5000）")
        parser.add_argument("--max-batches", type=int, default=None, help="单次最多批数（默认 200）")

    def handle(self, *args, **options):
        kwargs = {}
        if options["days"] is not None:
            kwargs["grace_days"] = options["days"]
        if options["batch_size"] is not None:
            kwargs["batch_size"] = options["batch_size"]
        if options["max_batches"] is not None:
            kwargs["max_batches"] = options["max_batches"]
        count = prune_orphan_flows(**kwargs)
        self.stdout.write(self.style.SUCCESS(f"访问流空流回收完成: 删除 {count} 行"))
