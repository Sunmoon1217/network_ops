"""同步阿里云 SLB 配置行（实例 / 监听 / 修饰对象 / 服务器组 / 后端）。

beat 周期条目 ``aliyun-slb-sync`` 与本命令共用同一入口（``ingest.tasks.sync_aliyun_slb``，
只拆发：逐云逐账号投实例 / 证书 / ACL 清单任务，监听清单与逐实例 / 逐组 / 逐监听详情在链内
自行衔接）与调度开关：条目被禁用时默认跳过（``--force`` 强制）。

    python manage.py sync_aliyun_slb                    # 投递入口任务（不阻塞）
    python manage.py sync_aliyun_slb --sync             # 本进程同步跑完整条链（清单→逐实例/逐组/逐监听）
    python manage.py sync_aliyun_slb --account prod/主账号   # 只同步一朵云的一个账号（云名=该云默认凭证）
    python manage.py sync_aliyun_slb --prune            # 删掉各账号下本次未出现的资源（默认不删）
    python manage.py sync_aliyun_slb --dry-run          # 只采集与试算（隐含 --sync，不写库不投递）
    python manage.py sync_aliyun_slb --force            # 忽略调度条目禁用开关

prune 默认关闭；开启后按「账号范围」删（不会跨账号误删）。投递模式需要 broker（Redis）可达。
链路与字段映射见 handbook/assets.md「云平台 SLB」。
"""

from typing import Any, cast

from django.core.management.base import BaseCommand, CommandError

from core.taskcatalog import entry_disabled


class Command(BaseCommand):
    help = "投递（默认）或同步执行一次阿里云 SLB 同步；调度条目禁用时跳过（--force 强制）"

    def add_arguments(self, parser):
        parser.add_argument("--account", help="账号：复合键 云/账号（如 prod/主账号），或云名（取该云默认凭证）；缺省同步全部云的全部账号")
        parser.add_argument("--prune", action="store_true", help="删除各账号下本次未出现的资源（默认不删）")
        parser.add_argument("--dry-run", action="store_true", help="只采集与试算，不写库（本进程执行，隐含 --sync）")
        parser.add_argument("--sync", action="store_true", help="在本进程同步执行完整链（不走 worker）")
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
