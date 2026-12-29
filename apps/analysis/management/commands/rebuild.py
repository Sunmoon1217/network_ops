"""重建派生快照：``access-flows``（访问流）与 ``internet-soft``（软资产大表）。

    manage.py rebuild access-flows --device fw-bj-01      # 投递到 access_flow 队列（默认）
    manage.py rebuild access-flows --all                  # 全部防火墙设备逐台投递
    manage.py rebuild access-flows --device fw-bj-01 --force  # 强制重建（忽略签名未变跳过）
    manage.py rebuild access-flows --device fw-bj-01 --sync   # 不经 celery，进程内按策略重建
    manage.py rebuild internet-soft                       # 全量重建软资产大表快照

``access-flows`` 默认走 celery worker，由 worker 内线程池按策略直接写库，与在线链路一致；
``--sync`` 直接调 ``policy_expand.rebuild_device``（同样按流批量写库、不占整机内存），
用于 broker 不可达、或只想快速修一台设备的场景。
``internet-soft`` 与 beat 周期条目 ``internet-soft-rebuild`` 跑同一条链路。
"""

from django.core.management.base import BaseCommand, CommandError

from analysis.internet_soft import rebuild_internet_soft
from analysis.policy_expand import rebuild_device
from assets.models import Device


class Command(BaseCommand):
    help = "重建派生快照：access-flows（访问流）或 internet-soft（软资产大表）"

    def add_arguments(self, parser):
        parser.add_argument("target", choices=("access-flows", "internet-soft"), help="重建对象：access-flows 或 internet-soft")
        parser.add_argument("--device", action="append", metavar="HOSTNAME", help="access-flows 设备主机名，可重复；同一台重复传入会去重")
        parser.add_argument("--all", action="store_true", help="access-flows 处理所有防火墙设备")
        parser.add_argument("--sync", action="store_true", help="access-flows 进程内直接重建（不经过 celery，broker 挂了也能用；本身就是全量重建）")
        parser.add_argument("--force", action="store_true", help="access-flows 强制重建（忽略已应用签名未变化跳过；--sync 本身即全量重建）")

    def handle(self, *args, **options):
        if options["target"] == "internet-soft":
            if options["device"] or options["all"] or options["sync"] or options["force"]:
                raise CommandError("internet-soft 不接受 --device / --all / --sync / --force")
            count = rebuild_internet_soft()
            self.stdout.write(self.style.SUCCESS(f"软资产大表快照已重建: {count} 行"))
            return
        if options["all"] and options["device"]:
            raise CommandError("access-flows 的 --device 与 --all 不能同时使用")
        if not options["all"] and not options["device"]:
            raise CommandError("access-flows 需要 --device 或 --all")
        self._access_flows(options)

    def _access_flows(self, options) -> None:
        devices = self._resolve(options)
        if not devices:
            return
        if options["sync"]:
            total_created = total_updated = 0
            for device in devices:
                created, updated = rebuild_device(device)
                total_created += created
                total_updated += updated
                self.stdout.write(f"  {device.hostname}: +{created} ~{updated}")
            self.stdout.write(self.style.SUCCESS(f"完成（sync）：{len(devices)} 台，+{total_created} ~{total_updated}"))
            return

        # 延迟 import：便于测试 monkeypatch 投递触点（configs → analysis）
        from configs.trigger import request_rebuild

        for device in devices:
            request_rebuild(device.pk, device.hostname, force=bool(options["force"]))
        suffix = "（强制重建）" if options["force"] else ""
        message = f"已投递 {len(devices)} 台设备的重建任务{suffix}（队列 access_flow，需有 worker 消费；系统配置 ACCESS_FLOW_DISPATCH=false 时普通投递为空操作，--force 会绕过）"
        self.stdout.write(self.style.SUCCESS(message))

    def _resolve(self, options) -> list[Device]:
        if options["all"]:
            devices = list(Device.objects.filter(device_type="firewall").order_by("pk"))
        else:
            names: list[str] = options["device"]
            found = {device.hostname: device for device in Device.objects.filter(hostname__in=names)}
            missing = [name for name in names if name not in found]
            if missing:
                raise CommandError("设备不存在: " + ", ".join(missing))
            # 按 pk 去重（同一个 hostname 重复传入只投一次）
            devices = sorted(found.values(), key=lambda device: device.pk)
            skipped = [device.hostname for device in devices if device.device_type != "firewall"]
            if skipped:
                self.stdout.write("跳过非防火墙设备（访问流只来自防火墙策略）: " + ", ".join(skipped))
            devices = [device for device in devices if device.device_type == "firewall"]
        if not devices:
            self.stdout.write("没有匹配的设备")
        return devices
