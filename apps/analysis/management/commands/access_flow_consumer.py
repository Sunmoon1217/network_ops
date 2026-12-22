"""访问流（AccessFlow）的单写者消费进程：从 Redis Stream 取展开结果并入库。

**只能跑一个实例**（消费者组会把消息摊给多个成员，多起一个就变成多写者，
「先查后合并」的前提就没了）——docker-compose 里的 access-flow-consumer 就是这一个。

每条消息 = 一台设备的完整重建；**入库成功才 XACK**，失败不 ack（留在 PEL 等收尸）；
重投到阈值则**处理前判死**（XACK + XDEL），防止超大载荷反复打挂进程。
心跳语义、XAUTOCLAIM 时机与判死理由见 handbook/analysis.md
"""

import signal
import time
from logging import getLogger
from typing import cast

from django.core.management.base import BaseCommand

from core import config

logger = getLogger(__name__)


class Command(BaseCommand):
    help = "访问流单写者消费进程（只能跑一个实例）：XREADGROUP → 重建入库 → XACK"

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=10, help="每轮最多取多少条消息（默认 10）")
        parser.add_argument("--block", type=int, default=5000, help="XREADGROUP 阻塞毫秒数（默认 5000）")
        parser.add_argument(
            "--once",
            action="store_true",
            help="处理完当前积压就退出（冒烟/排障用；正常常驻不加）",
        )

    def handle(self, *args, **options):
        from analysis.access_stream import GROUP, STREAM, beat, consumer_name, ensure_group, get_redis

        count, block, once = options["count"], options["block"], options["once"]
        client = get_redis()
        ensure_group(client)
        name = consumer_name()

        stopping = False

        def _stop(signum, _frame):
            # 收到 SIGTERM/SIGINT 只立旗：让当前批次处理完（ack 掉）再退，不截断事务
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        # 操作者可见走 BaseCommand 输出通道（不受 DJANGO_LOG_LEVEL 摆布）；
        # 显式 flush，保证重定向到文件时这一行立即落盘。
        self.stdout.write(f"访问流消费启动: stream={STREAM} group={GROUP} consumer={name}")
        self.stdout.flush()
        beat(client)

        while not stopping:
            # 心跳在每轮**开头**盖：语义是「进程还活着」，读超时走 except 也得盖章，
            # 否则持续失败会让心跳停更、healthcheck 把活着的进程判死。
            beat(client)
            try:
                # 返回类型是宽 Union，运行期形状固定，cast 成真实形状免得逐分支推断报错
                responses = cast(
                    "list[tuple[str, list[tuple[str, dict]]]] | None",
                    client.xreadgroup(GROUP, name, {STREAM: ">"}, count=count, block=block),
                )
            except Exception:
                logger.exception("XREADGROUP 失败，5 秒后重试")
                if once:
                    break
                time.sleep(5)
                continue

            for _stream_name, messages in responses or []:
                # 弹出即释放：整轮载荷（每条最坏几十 MB）不压到轮末
                while messages:
                    message_id, fields = messages.pop(0)
                    self._process(client, message_id, fields)

            # 收尸：上次没来得及 ack 就退出的成员留下的消息。空闲超 60s 才接管，
            # 避免抢还在正常处理中的批次。
            try:
                claimed = client.xautoclaim(STREAM, GROUP, name, min_idle_time=60_000, start_id="0-0", count=count)
                pending = list(claimed[1]) if len(claimed) >= 2 else []
                while pending:
                    message_id, fields = pending.pop(0)
                    self._process(client, message_id, fields)
            except Exception:
                logger.warning("XAUTOCLAIM 失败（忽略，下一轮再试）", exc_info=True)

            if once:
                break

        self.stdout.write("访问流消费已退出")
        self.stdout.flush()

    def _process(self, client, message_id, fields) -> None:
        from analysis.access_stream import GROUP, STREAM, ChunkWaitingError, as_str, handle_message

        # 判死必须在处理**之前**：超大载荷 OOM 是 SIGKILL，进不了 except
        deliveries = self._deliveries(client, message_id)
        max_deliveries = config.get_int("ACCESS_FLOW_MAX_DELIVERIES")
        if deliveries is not None and deliveries >= max_deliveries:
            client.xack(STREAM, GROUP, message_id)
            client.xdel(STREAM, message_id)
            hostname = as_str(fields.get(b"hostname", fields.get("hostname")))
            device_id = as_str(fields.get(b"device_id", fields.get("device_id")))
            logger.critical(
                "访问流消息判死（已投递 %s 次 ≥ %s），丢弃并停止重投: message=%s device=%s(%s)；如需重建: manage.py rebuild access-flows --device %s",
                deliveries,
                max_deliveries,
                as_str(message_id),
                device_id,
                hostname,
                hostname,
            )
            return

        try:
            started = time.perf_counter()
            created, updated = handle_message(fields, client=client)
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            client.xack(STREAM, GROUP, message_id)
            logger.info("已入库 %s: +%s ~%s 耗时=%dms", as_str(message_id), created, updated, elapsed_ms)
        except ChunkWaitingError as exc:
            # 多片批次前片还没入库：不 ack，等 XAUTOCLAIM 重投（或前片重试成功后处理）
            logger.info("访问流分片暂缓（不 ack，等待重投）: %s %s", as_str(message_id), exc)
        except Exception:
            # 不 ack：消息留在 PEL，等 XAUTOCLAIM 重投；持续失败靠日志暴露
            logger.exception("处理访问流消息失败（不 ack，等待重投）: %s", as_str(message_id))

    def _deliveries(self, client, message_id) -> int | None:
        """这条消息已投递多少次；查不到或查询失败返回 None（按首次投递处理）。"""
        from analysis.access_stream import GROUP, STREAM, as_str

        try:
            entries = client.xpending_range(STREAM, GROUP, min=message_id, max=message_id, count=1) or []
        except Exception:
            logger.warning("XPENDING 查询投递次数失败（按首次投递处理）: %s", as_str(message_id), exc_info=True)
            return None
        for entry in entries:
            if as_str(entry.get("message_id")) == as_str(message_id):
                return int(entry.get("times_delivered") or 0)
        return None
