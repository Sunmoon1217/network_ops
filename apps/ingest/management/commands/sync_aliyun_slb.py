"""同步阿里云 SLB 配置行（实例 / 监听 / 服务器组 / 后端）。

beat 周期条目 ``aliyun-slb-sync`` 投递的是 celery 编排任务（``ingest.tasks.sync_aliyun_slb``：
清单层三任务 + 按实例扇出详情）；本命令默认也投那条任务，``--sync`` / ``--dry-run`` 则改走
``ingest.tasks.run_aliyun_slb_sync()``——同一套采集与落库函数，只是在本进程串行跑完。
调度开关两边共用：条目被禁用时默认跳过（``--force`` 强制）。

    python manage.py sync_aliyun_slb                # 投递 celery 任务（不阻塞）
    python manage.py sync_aliyun_slb --sync         # 本进程同步执行
    python manage.py sync_aliyun_slb --account test # 指定账号
    python manage.py sync_aliyun_slb --prune        # 删掉本次未出现的实例
    python manage.py sync_aliyun_slb --dry-run      # 只采集与试算（隐含 --sync）
    python manage.py sync_aliyun_slb --force        # 忽略调度条目禁用开关

prune 默认关闭：同一张表可能装着多账号 / 多地域资源，按「没出现」删会跨账号误删；投递模式下
``--prune`` 只作用于清单任务（详情任务看到的是子集）。链路与字段映射见 handbook/integrations.md
「阿里云通道」与 handbook/assets.md「云平台 SLB」。
"""

from django.core.management.base import BaseCommand, CommandError

from core.taskcatalog import entry_disabled


class Command(BaseCommand):
    help = "投递（默认）或同步执行一次阿里云 SLB 同步；调度条目禁用时跳过（--force 强制）"

    def add_arguments(self, parser):
        parser.add_argument("--account", help="阿里云账号名（默认取第一个凭据齐全的账号）")
        parser.add_argument("--prune", action="store_true", help="删除本次未出现的实例（默认不删）")
        parser.add_argument("--dry-run", action="store_true", help="只采集与试算，不写库（本进程执行）")
        parser.add_argument("--sync", action="store_true", help="在本进程同步执行（不走 worker）")
        parser.add_argument("--force", action="store_true", help="忽略调度条目的禁用开关，强制执行")

    def handle(self, *args, **options):
        account = options.get("account")
        prune = options["prune"]

        if not options["force"] and entry_disabled("aliyun-slb-sync"):
            raise CommandError("调度条目 aliyun-slb-sync 已禁用，跳过（--force 强制执行）")

        # dry-run 只在本进程有意义：隐含 --sync
        if options["dry_run"]:
            options["sync"] = True

        try:
            if options["sync"]:
                from ingest.tasks import run_aliyun_slb_sync

                result = run_aliyun_slb_sync(account=account, prune=prune, dry_run=options["dry_run"])
                if options["dry_run"]:
                    self.stdout.write(f"[dry-run] 采集到 {result['instances']} 个实例，未写库")
                    return
                self.stdout.write(
                    self.style.SUCCESS(f"阿里云 SLB 同步完成：实例 {result['instances']} 个，新增 {result['created']}，更新 {result['updated']}，删除 {result['deleted']}")
                )
            else:
                from ingest.tasks import sync_aliyun_slb

                async_result = sync_aliyun_slb.delay(account, prune)  # type: ignore[attr-defined]
                self.stdout.write(f"已投递 {async_result.id}")
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError(f"阿里云 SLB 同步失败: {exc}") from exc
