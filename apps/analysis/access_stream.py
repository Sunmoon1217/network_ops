"""访问流的生产者-消费者通道：Redis Stream + 单写者入库。

celery worker 并行展开 → XADD → 唯一 consumer 摘旧上下文 + 合并入库 → 成功才 XACK。
**单写者**是「先查后合并 + bulk」成立的前提，也意味着 consumer 只能跑一个实例。
恢复语义与积压口径见 handbook/analysis.md；投递触发在 ``configs.trigger``。
"""

from __future__ import annotations

import json
import os
import socket
import time
from contextlib import contextmanager
from functools import lru_cache
from logging import getLogger
from typing import Any, cast

from django.conf import settings

from core.runtime import get_setting

logger = getLogger(__name__)

STREAM = "access_flow_stream"
GROUP = "access_flow_consumers"
#: 消费者每轮循环盖一次章，compose 的 healthcheck 据此判断进程还活着
HEARTBEAT_KEY = "access_flow:heartbeat"


def as_str(value) -> str:
    """redis 响应值统一转 str。

    client 是 ``decode_responses=False``，组名/消息 ID/字段值都是 bytes：直接与 str 常量
    比较恒为 False，``str(bytes)`` 又会得到 ``"b'...'"`` 伪 ID（XRANGE 报 Invalid stream ID）。
    凡读响应做比较/拼接/展示，一律过这里。
    """
    if value is None:
        return ""
    return value.decode() if isinstance(value, bytes) else str(value)


@lru_cache(maxsize=1)
def get_redis():
    """进程内共享一个连接池（decode_responses=False：消息体按 bytes 处理）。

    ``socket_timeout`` 必须大于消费端 ``XREADGROUP`` 的 ``block``（5s）：相等时 stream
    一空就每轮必抛 TimeoutError（消费循环空转、心跳停更）。
    """
    import redis

    return redis.from_url(settings.REDIS_URL, socket_timeout=10, socket_connect_timeout=5)


def stream_maxlen() -> int:
    """Stream 硬上限：背压阈值是主动限流，这个是爆内存的最后防线。"""
    return get_setting("ACCESS_FLOW_MAX_QUEUE") * 4


def backlog() -> int:
    """当前**未投递给消费者**的积压条数——生产者据此做背压判断。

    口径是 XINFO GROUPS 的 ``lag``，**不是 XLEN**：XACK 不删条目，已消费的会躺到 maxlen
    trim 才走，用 XLEN 会把「消化完了但条目还躺着」误判成积压。Redis 不可达返回 0
    （不背压）：真正的失败会在随后的加锁/投递处暴露并转成重试。
    """
    try:
        client = get_redis()
        for group in client.xinfo_groups(STREAM):
            if as_str(group.get("name")) != GROUP:
                continue
            lag = group.get("lag")
            if lag is not None:
                return int(lag)
            # lag 未知（条目被 trim 过 / 旧版 redis）：退回 XLEN 估算，宁紧勿漏
            return client.xlen(STREAM)
        return 0  # 组不存在（Stream 未建或键刚被清）：无积压
    except Exception:
        logger.warning("读取 %s 积压长度失败（按 0 处理）", STREAM, exc_info=True)
        return 0


def ensure_group(client=None) -> None:
    """消费者组不存在就建（mkstream=True：Stream 键本身也一并创建）。"""
    import redis

    client = client or get_redis()
    try:
        client.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        logger.info("消费者组 %s/%s 已创建", STREAM, GROUP)
    except redis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def encode_message(device, flows: list[dict]) -> dict[str, str]:
    """展开结果 → Stream 消息字段。

    载荷压成紧凑 JSON（一台设备最坏十几万组合，分隔符的空白都不该浪费）；设备信息
    在顶层带一份，消费侧回填 contexts 时以此为准（生产者/消费者只认这一个来源）。
    """
    wire = [[list(flow["key"]), list(flow["contexts"].values())] for flow in flows]
    return {
        "device_id": str(device.pk),
        "hostname": device.hostname,
        "flows": json.dumps(wire, separators=(",", ":"), ensure_ascii=False),
    }


#: 载荷告警线：消费端把每条消息整条物化进内存，超过就在生产侧点名内存大户设备
_WARN_PAYLOAD_BYTES = 5 * 1024 * 1024


def publish(device, flows: list[dict], client=None) -> None:
    client = client or get_redis()
    # 计时口径：序列化 = wire 构造 + json.dumps + 载荷字节统计，投递 = XADD
    encode_started = time.perf_counter()
    # redis 8.1 的 xadd 形如 ``fields: Dict[FieldT, EncodableT]``：FieldT 是值约束 TypeVar
    # 且嵌在不变位置，pyright 无法从 dict[str, str] 反推——运行期签名兼容，cast 掉即可。
    fields = cast("Any", encode_message(device, flows))
    size = sum(len(v.encode()) for v in fields.values())
    encode_ms = (time.perf_counter() - encode_started) * 1000
    add_started = time.perf_counter()
    client.xadd(STREAM, fields, maxlen=stream_maxlen(), approximate=True)
    add_ms = (time.perf_counter() - add_started) * 1000
    logger.info(
        "[访问流计时] 设备=%s 流=%d 序列化=%dms 投递=%dms 载荷=%dKB",
        device.hostname,
        len(flows),
        round(encode_ms),
        round(add_ms),
        size // 1024,
    )
    if size >= _WARN_PAYLOAD_BYTES:
        logger.warning(
            "访问流消息载荷 %s 字节（device=%s %s，%s 条组合）——这台设备是消费端内存大户",
            size,
            device.pk,
            device.hostname,
            len(flows),
        )


def decode_message(fields: dict) -> tuple[int, list[dict]]:
    """消息字段 → ``upsert_flows`` 的输入；contexts 的键在消费侧按 (设备, 策略) 重建。"""

    def text(name: str) -> str:
        raw = fields.get(name, fields.get(name.encode() if isinstance(name, str) else name))
        if raw is None:
            raise ValueError(f"访问流消息缺少字段: {name}")
        return raw.decode() if isinstance(raw, bytes) else str(raw)

    device_id = int(text("device_id"))
    hostname = text("hostname")
    flows: list[dict] = []
    for key, contexts in json.loads(text("flows")):
        context_map = {}
        for context in contexts:
            filled = {**context, "device_id": device_id, "hostname": hostname}
            context_map[f"{device_id}:{filled['policy_pk']}"] = filled
        # 旧 wire 消息按位补齐到十一元组，否则消费侧 key[10] 直接 IndexError 崩掉
        # consumer：九元组（无 action 位）按 allow 兜底（deny 行由下一次 rebuild 的
        # sync_device 拆正）；十元组（中间态，无 service_name 位）在 port2 与 action
        # 之间插空串——都是"非占位流"的形状，占位行由下一次 rebuild 按新键生成。
        key = tuple(key)
        if len(key) == 9:
            key = (*key, "allow")
        if len(key) == 10:
            key = (*key[:9], "", key[9])
        flows.append({"key": key, "contexts": context_map})
    return device_id, flows


def handle_message(fields: dict) -> tuple[int, int]:
    """消费一条消息：把该设备的访问流状态**同步**成消息里的展开结果。

    ``sync_device`` = 先合并写入、再摘残留，同一事务——整台设备自足，一条消息就是
    完整状态；重复投递 / 乱序重放都收敛到同一份最终状态（两步皆空操作）。
    """
    from analysis.policy_expand import sync_device

    decode_started = time.perf_counter()
    device_id, flows = decode_message(fields)
    decode_ms = (time.perf_counter() - decode_started) * 1000
    logger.info("[访问流计时] 设备=%s 流=%d decode=%dms", device_id, len(flows), round(decode_ms))
    return sync_device(device_id, flows)


@contextmanager
def device_lock(device_id: int, timeout: int = 600):
    """同设备互斥：``acks_late`` 重投可能让两份任务同时跑，锁挡住后来者。

    ``blocking=False``：拿不到**立刻**返回 False，由调用方决定（转 retry 释放进程），
    不在这里等——等待就是把 worker 进程占死。
    """
    lock = get_redis().lock(f"access_flow:device:{device_id}", timeout=timeout, blocking_timeout=0)
    acquired = lock.acquire(blocking=False)
    try:
        yield acquired
    finally:
        if acquired:
            try:
                lock.release()
            except Exception:
                # 超过 timeout 后锁已被 Redis 自动释放，release 会失败——任务本身已经
                # 跑完，这里只需别让收尾动作掩盖真实结果
                logger.warning("释放设备锁失败（可能已超时自动释放）: device=%s", device_id, exc_info=True)


def consumer_name() -> str:
    """消费者成员名：主机名 + pid，重启后是新成员（旧成员的 PEL 靠 xautoclaim 收尸）。"""
    return f"{socket.gethostname()}:{os.getpid()}"


def beat(client=None) -> None:
    """盖心跳章（带 TTL，进程死掉后章自然过期）。"""
    client = client or get_redis()
    client.set(HEARTBEAT_KEY, str(time.time()), ex=300)
