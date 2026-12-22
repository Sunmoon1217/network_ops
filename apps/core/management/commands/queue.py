"""队列积压巡检：``status`` 看数量与告警，``backlog`` 看积压明细（都只读、不干预）。

    python manage.py queue                  # 状态表格 + 告警，超阈值退出码 1（可接 cron）
    python manage.py queue status --json    # 机器可读（含 thresholds / alerts）
    python manage.py queue backlog          # 各队列排队消息 + 访问流 Stream 点名清单
    python manage.py queue backlog --limit 50 --json

采集逻辑在 ``analysis.monitor.queue``（与 API 同源）：``status`` 用 ``collect``，
``backlog`` 用 ``collect_backlog``。Redis 不可达时如实降级（``redis_ok=False``），
``status`` 退出码 1；``backlog`` 只打印原因。
"""

import json
import sys

from django.core.management.base import BaseCommand

from analysis.monitor.queue import DEFAULT_THRESHOLDS, collect, collect_backlog


class Command(BaseCommand):
    help = "队列积压巡检（只读）：status 数量/告警/退出码，backlog 排队与待确认明细"

    def add_arguments(self, parser):
        parser.add_argument("action", nargs="?", choices=("status", "backlog"), default="status", help="status（默认）或 backlog（积压明细）")
        parser.add_argument("--json", action="store_true", help="输出 JSON（机器可读）")
        parser.add_argument("--limit", type=int, default=20, help="backlog 每个清单最多显示条数（默认 20）")
        parser.add_argument("--max-queue", type=int, help=f"单队列积压告警阈值（默认 {DEFAULT_THRESHOLDS['max_queue']}）")
        parser.add_argument("--max-unacked", type=int, help=f"执行中未确认告警阈值（默认 {DEFAULT_THRESHOLDS['max_unacked']}）")
        parser.add_argument("--max-stream-lag", type=int, help=f"Stream 未消费积压告警阈值（默认 {DEFAULT_THRESHOLDS['max_stream_lag']}）")
        parser.add_argument("--max-pending", type=int, help=f"PEL 待确认告警阈值（默认 {DEFAULT_THRESHOLDS['max_pending']}）")
        parser.add_argument("--max-deliveries", type=int, help=f"单条消息重投次数告警阈值（默认 {DEFAULT_THRESHOLDS['max_deliveries']}）")
        parser.add_argument("--heartbeat-stale", type=int, help=f"心跳过期告警阈值秒数（默认 {DEFAULT_THRESHOLDS['heartbeat_stale']}）")

    def handle(self, *args, **options):
        if options["action"] == "backlog":
            self._backlog(options)
            return
        self._status(options)

    def _status(self, options) -> None:
        thresholds = {
            key: options[flag]
            for key, flag in (
                ("max_queue", "max_queue"),
                ("max_unacked", "max_unacked"),
                ("max_stream_lag", "max_stream_lag"),
                ("max_pending", "max_pending"),
                ("max_deliveries", "max_deliveries"),
                ("heartbeat_stale", "heartbeat_stale"),
            )
            if options[flag] is not None
        }
        stats = collect(thresholds=thresholds or None)

        if options["json"]:
            self.stdout.write(json.dumps(stats, ensure_ascii=False))
        else:
            self._render_status(stats)

        for alert in stats["alerts"]:
            # 告警同时落日志：cron 场景下即使丢弃 stdout，日志里也持续可见
            self.stdout.write(f"[{alert['level']}] {alert['message']}")
        if stats["alerts"] or not stats["redis_ok"]:
            sys.exit(1)

    def _backlog(self, options) -> None:
        stats = collect_backlog(limit=options["limit"])
        if options["json"]:
            self.stdout.write(json.dumps(stats, ensure_ascii=False))
        else:
            self._render_backlog(stats)

    def _render_status(self, stats: dict) -> None:
        """人看的表格（对齐列宽，阈值随行标注）。"""
        if not stats["redis_ok"]:
            self.stdout.write(f"Redis 不可达: {stats['error']}")
            return
        t = stats["thresholds"]

        self.stdout.write("celery 队列（排队未执行）:")
        for name, length in stats["queues"].items():
            self.stdout.write(f"  {name:<20} {length:>8} 条")
        self.stdout.write(f"  {'执行中未确认(unacked)':<20} {stats['unacked']:>8} 条  (阈值 {t['max_unacked']})")

        stream = stats["stream"] or {}
        backlog = stream.get("lag") if stream.get("lag") is not None else stream.get("xlen", 0)
        self.stdout.write("访问流 Stream:")
        self.stdout.write(f"  {'未消费积压(lag)':<20} {backlog:>8} 条  (阈值 {t['max_stream_lag']})")
        self.stdout.write(f"  {'待确认(PEL)':<20} {stream.get('pending', 0):>8} 条  (阈值 {t['max_pending']})")
        self.stdout.write(f"  {'总条数(xlen)':<20} {stream.get('xlen', 0):>8} 条  (含已消费未 trim)")
        self.stdout.write(f"  {'组内消费者':<20} {stream.get('consumers', 0):>8} 个")

        heartbeat = stats.get("heartbeat_age")
        label = "缺失" if heartbeat is None else f"{int(heartbeat)}s 前"
        self.stdout.write(f"  {'消费者心跳':<20} {label:>8}     (过期阈值 {t['heartbeat_stale']}s)")

        for entry in stream.get("top_pending") or []:
            self.stdout.write(f"  重投最多: {entry['id']} 已投 {entry['deliveries']} 次, 空闲 {entry['idle_ms'] // 1000}s")

    def _render_backlog(self, stats: dict) -> None:
        """积压明细：celery 排队消息 / Stream PEL / Stream 未投递三段点名。"""
        if not stats["redis_ok"]:
            self.stdout.write(f"Redis 不可达: {stats['error']}")
            return
        limit = stats["limit"]

        self.stdout.write(f"celery 队列排队消息（每个队列最多 {limit} 条）:")
        for name, items in stats["queues"].items():
            self.stdout.write(f"  [{name}] {len(items)} 条")
            for item in items:
                task = item["task"] or "<任务名缺失>"
                suffix = "（解码失败，原文预览）" if item["decode_error"] else ""
                self.stdout.write(f"    {task}  id={item['id'] or '-'}  args={item['args'] or '-'}{suffix}")

        stream = stats["stream"]
        self.stdout.write(f"\n访问流 Stream · 待确认（PEL，最多 {limit} 条，重投高=毒消息）:")
        if not stream["pending"]:
            self.stdout.write("  （无）")
        for entry in stream["pending"]:
            host = entry["hostname"] or f"device {entry['device_id']}"
            self.stdout.write(f"  {entry['id']}  {host}  空闲 {entry['idle_ms'] // 1000}s  已重投 {entry['deliveries']} 次")

        self.stdout.write(f"\n访问流 Stream · 未投递积压（lag 口径，最多 {limit} 条）:")
        if not stream["undelivered"]:
            self.stdout.write("  （无）")
        for entry in stream["undelivered"]:
            host = entry["hostname"] or f"device {entry['device_id']}"
            self.stdout.write(f"  {entry['id']}  {host}")
