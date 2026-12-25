"""访问流的生产者-消费者通道：Redis Stream + 单写者入库。

celery worker 按策略流式展开 → 按片 XADD（每片带 batch_id/seq/last）→ 唯一 consumer
摘旧上下文 + 分片合并入库 → 成功才 XACK。单片 / 旧格式消息按整机 ``sync_device``
差量同步；多片批次首片先清设备旧关系/策略再写入，旧流候选留到末片写入后再清理（本轮
仍命中的旧流直接复用）；后续片只增量合并（首片未入库时后续片抛
``ChunkWaitingError`` 不 ack，等待重投）。

**单写者**是「先查后合并 + bulk」成立的前提，也意味着 consumer 只能跑一个实例。
恢复语义与积压口径见 handbook/analysis.md；投递触发在 ``configs.trigger``。
"""

from __future__ import annotations

import json
import os
import socket
import time
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from logging import getLogger
from typing import Any, Iterable, Iterator, cast

from django.conf import settings

from core import config

logger = getLogger(__name__)

STREAM = "access_flow_stream"
GROUP = "access_flow_consumers"
#: 消费者每轮循环盖一次章，compose 的 healthcheck 据此判断进程还活着
HEARTBEAT_KEY = "access_flow:heartbeat"
#: 单设备最新批次版本（越大越新）：过期批次的分片/重投直接跳过
BATCH_KEY_PREFIX = "access_flow:batch:"
#: 多片批次首片已入库的标记：后续片未见标记时等待重投
CLEARED_KEY_PREFIX = "access_flow:cleared:"
#: 多片批次首片留下的旧候选流 key_hash（32 位 hex），末片写入后再清理未再命中的旧流
ORPHANS_KEY_PREFIX = "access_flow:orphans:"
_BATCH_TTL = 7 * 24 * 3600
#: 载荷告警线：单片超过就在生产侧点名（正常按配置切片后应远低于此值）
_WARN_PAYLOAD_BYTES = 5 * 1024 * 1024


class ChunkWaitingError(Exception):
    """多片批次的前片尚未入库，当前片暂不处理（不 ack，等待重投）。"""


@dataclass(frozen=True)
class FlowBatch:
    device_id: int
    hostname: str
    batch_id: str | None
    seq: int
    last: bool
    flows: list[dict]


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
    return config.get_int("ACCESS_FLOW_MAX_QUEUE") * 4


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


def batch_key(device_id: int) -> str:
    return f"{BATCH_KEY_PREFIX}{device_id}"


def cleared_key(device_id: int, batch_id: str) -> str:
    return f"{CLEARED_KEY_PREFIX}{device_id}:{batch_id}"


def orphans_key(device_id: int, batch_id: str) -> str:
    return f"{ORPHANS_KEY_PREFIX}{device_id}:{batch_id}"


def encode_candidate_ids(ids: Iterable[str]) -> bytes:
    """候选流 key_hash（32 位 hex）→ 紧凑二进制（每个 16 字节）：447K 个约 7.2MB。"""
    return b"".join(bytes.fromhex(str(value)) for value in ids)


def decode_candidate_ids(raw) -> list[str]:
    """``encode_candidate_ids`` 的逆过程；接受 bytes（真实 Redis）或 str（测试假 client）。

    旧版本用 int64 id 编码（字节数可能是 16 的倍数）；长度不对按空处理，只损失一次清理。
    """
    if not raw:
        return []
    data = raw if isinstance(raw, bytes) else str(raw).encode()
    if len(data) % 16:
        logger.warning("候选标记长度异常（%d 字节），按空处理", len(data))
        return []
    return [data[index : index + 16].hex() for index in range(0, len(data), 16)]


def new_batch_id() -> str:
    """进程内单调可比较的批次 ID（纳秒字符串）；同设备发布受 device_lock 串行。"""
    return str(time.time_ns())


def _chunk_rows() -> int:
    return max(1, config.get_int("ACCESS_FLOW_CHUNK_ROWS"))


def _chunk_bytes() -> int:
    return max(1024, config.get_int("ACCESS_FLOW_CHUNK_BYTES"))


def _policy_pk(context_key: str, context: dict) -> int:
    raw = context.get("policy_pk")
    if raw is None:
        raw = str(context_key).rsplit(":", 1)[-1]
    return int(raw)


def _entry_width(key: tuple) -> int:
    """单条流键 JSON 的近似字节数（粗估控片，不重复序列化）。"""
    return 24 + sum(len(str(part)) for part in key)


def _context_width(context: dict) -> int:
    return len(json.dumps(context, separators=(",", ":"), ensure_ascii=False)) + 8


def _chunk_fields(device, batch_id: str, seq: int, last: bool, policies: dict[int, dict], flow_policies: dict[tuple, list[int]]) -> dict[str, str]:
    flow_wire = [[list(key), pks] for key, pks in flow_policies.items()]
    policy_wire = list(policies.values())
    return {
        "device_id": str(device.pk),
        "hostname": device.hostname,
        "batch_id": batch_id,
        "seq": str(seq),
        "last": "1" if last else "0",
        # 策略上下文按策略去重随片发送，流条目只带 policy_pk 列表（context 不再逐流重复）
        "policies": json.dumps(policy_wire, separators=(",", ":"), ensure_ascii=False),
        "flows": json.dumps(flow_wire, separators=(",", ":"), ensure_ascii=False),
    }


def encode_chunks(device, flows: Iterable[dict], *, batch_id: str | None = None) -> Iterator[tuple[dict[str, str], int]]:
    """流条目 → Stream 分片消息；产出 ``(fields, 本片流条目数)``。

    单条消息的行数 / 近似字节数受 ``ACCESS_FLOW_CHUNK_ROWS`` 与 ``ACCESS_FLOW_CHUNK_BYTES``
    约束；上下文只在首次出现的片里带一份。
    """
    batch_id = batch_id or new_batch_id()
    max_rows, max_bytes = _chunk_rows(), _chunk_bytes()
    policies: dict[int, dict] = {}
    flow_policies: dict[tuple, list[int]] = {}
    rows = approximate = seq = 0

    def take(last: bool) -> tuple[dict[str, str], int]:
        nonlocal policies, flow_policies, rows, approximate
        fields = _chunk_fields(device, batch_id, seq, last, policies, flow_policies)
        count = len(flow_policies)
        policies = {}
        flow_policies = {}
        rows = 0
        approximate = 0
        return (fields, count)

    for flow in flows:
        key = tuple(flow["key"])
        for context_key, context in flow["contexts"].items():
            policy_pk = _policy_pk(context_key, context)
            existing_pks = flow_policies.get(key)
            new_flow = existing_pks is None
            policy_pk_new = new_flow or policy_pk not in existing_pks
            new_policy = policy_pk not in policies
            add_bytes = (_entry_width(key) if new_flow else 0) + (10 if policy_pk_new else 0)
            if new_policy:
                add_bytes += _context_width(context)
            if flow_policies and (rows + (1 if new_flow else 0) > max_rows or approximate + add_bytes > max_bytes):
                yield take(False)
                seq += 1
                existing_pks = None
                new_flow = True
                policy_pk_new = True
                new_policy = True
                add_bytes = _entry_width(key) + 10 + _context_width(context)
            if new_policy:
                policies[policy_pk] = {**context, "device_id": context.get("device_id", device.pk), "hostname": context.get("hostname", device.hostname)}
            if existing_pks is None:
                existing_pks = []
                flow_policies[key] = existing_pks
                rows += 1
            if policy_pk not in existing_pks:
                existing_pks.append(policy_pk)
            approximate += add_bytes
    if flow_policies or seq == 0:
        yield take(True)


def encode_message(device, flows: list[dict], *, batch_id: str | None = None) -> dict[str, str]:
    """把一批流条目编码成单片消息（测试 / 小载荷用；生产者投递走 ``publish`` 分片）。"""
    policies: dict[int, dict] = {}
    flow_policies: dict[tuple, list[int]] = {}
    for flow in flows:
        key = tuple(flow["key"])
        pks = flow_policies.setdefault(key, [])
        for context_key, context in flow["contexts"].items():
            policy_pk = _policy_pk(context_key, context)
            if policy_pk not in policies:
                policies[policy_pk] = {**context, "device_id": context.get("device_id", device.pk), "hostname": context.get("hostname", device.hostname)}
            if policy_pk not in pks:
                pks.append(policy_pk)
    return _chunk_fields(device, batch_id or new_batch_id(), 0, True, policies, flow_policies)


def publish(device, flows: Iterable[dict], client=None) -> int:
    """按片把一台设备的流条目投递到 Stream，返回投递的流条目数。

    发布前先登记该设备的最新批次 ID；发布中途失败由任务重试时换新批次，消费者据此跳过
    旧批次残留分片。
    """
    client = client or get_redis()
    batch_id = new_batch_id()
    client.set(batch_key(device.pk), batch_id, ex=_BATCH_TTL)
    started = time.perf_counter()
    chunks = rows = total_bytes = max_bytes = 0
    for fields, count in encode_chunks(device, flows, batch_id=batch_id):
        size = sum(len(value.encode()) for value in fields.values())
        client.xadd(STREAM, cast("Any", fields), maxlen=stream_maxlen(), approximate=True)
        chunks += 1
        rows += count
        total_bytes += size
        max_bytes = max(max_bytes, size)
        if size >= _WARN_PAYLOAD_BYTES:
            logger.warning(
                "访问流单片载荷过大 %s 字节（device=%s %s，%s 条）——检查 ACCESS_FLOW_CHUNK_ROWS/BYTES",
                size,
                device.pk,
                device.hostname,
                count,
            )
    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "[访问流计时] 设备=%s 流=%d 分片=%d 序列化投递=%dms 载荷=%dKB 最大片=%dKB",
        device.hostname,
        rows,
        chunks,
        round(elapsed_ms),
        total_bytes // 1024,
        max_bytes // 1024,
    )
    return rows


def _field(fields: dict, name: str):
    return fields.get(name, fields.get(name.encode() if isinstance(name, str) else name))


def _field_text(fields: dict, name: str) -> str:
    raw = _field(fields, name)
    if raw is None:
        raise ValueError(f"访问流消息缺少字段: {name}")
    return raw.decode() if isinstance(raw, bytes) else str(raw)


def _normalize_key(raw) -> tuple:
    key = tuple(raw)
    # 旧 wire 消息按位补齐到十一元组，否则消费侧 key[10] 直接 IndexError 崩掉
    if len(key) == 9:
        key = (*key, "allow")
    if len(key) == 10:
        key = (*key[:9], "", key[9])
    return key


def decode_batch(fields: dict) -> FlowBatch:
    """消息字段 → ``FlowBatch``；兼容旧的整机单条 wire（无 batch_id / policies）。"""
    device_id = int(_field_text(fields, "device_id"))
    hostname = _field_text(fields, "hostname")
    batch_raw = _field(fields, "batch_id")
    batch_id = None if batch_raw is None else (batch_raw.decode() if isinstance(batch_raw, bytes) else str(batch_raw))
    seq_raw = _field(fields, "seq")
    seq = int(seq_raw.decode() if isinstance(seq_raw, bytes) else seq_raw) if seq_raw is not None else 0
    last_raw = _field(fields, "last")
    last = True if last_raw is None else as_str(last_raw) == "1"

    flows: list[dict] = []
    if _field(fields, "policies") is not None:
        policy_contexts: dict[int, dict] = {}
        for context in json.loads(_field_text(fields, "policies")):
            policy_pk = context.get("policy_pk")
            if policy_pk is None:
                continue
            policy_contexts[int(policy_pk)] = {**context, "device_id": device_id, "hostname": context.get("hostname", hostname)}
        for raw_key, raw_pks in json.loads(_field_text(fields, "flows")):
            pks = raw_pks if isinstance(raw_pks, list) else [raw_pks]
            context_map = {}
            for raw_pk in pks:
                policy_pk = int(raw_pk)
                context = policy_contexts.get(policy_pk)
                if context is not None:
                    context_map[f"{device_id}:{policy_pk}"] = context
            flows.append({"key": _normalize_key(raw_key), "contexts": context_map})
    else:
        for raw_key, contexts in json.loads(_field_text(fields, "flows")):
            context_map = {}
            for context in contexts:
                filled = {**context, "device_id": device_id, "hostname": hostname}
                context_map[f"{device_id}:{filled['policy_pk']}"] = filled
            flows.append({"key": _normalize_key(raw_key), "contexts": context_map})
    return FlowBatch(device_id=device_id, hostname=hostname, batch_id=batch_id, seq=seq, last=last, flows=flows)


def decode_message(fields: dict) -> tuple[int, list[dict]]:
    """消息字段 → ``(device_id, flows)``（兼容旧调用方；批次信息用 ``decode_batch``）。"""
    batch = decode_batch(fields)
    return batch.device_id, batch.flows


def _batch_rank(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _is_stale_batch(client, device_id: int, batch_id: str) -> bool:
    """批次版本比记录的旧 → 跳过（旧批次重投/延迟分片不得回写新数据）。"""
    try:
        raw = client.get(batch_key(device_id))
    except Exception:
        logger.warning("读取访问流批次版本失败（不拦截）: device=%s", device_id, exc_info=True)
        return False
    if raw is not None and _batch_rank(as_str(raw)) > _batch_rank(batch_id):
        return True
    if raw is None or as_str(raw) != batch_id:
        try:
            client.set(batch_key(device_id), batch_id, ex=_BATCH_TTL)
        except Exception:
            logger.warning("登记访问流批次版本失败: device=%s", device_id, exc_info=True)
    return False


def handle_message(fields: dict, client=None) -> tuple[int, int]:
    """消费一条消息：分片增量合并；单片 / 旧格式消息整机差量同步。

    多片批次首片（seq=0）清设备旧关系/策略并写入，把旧候选流 id 存进 ``access_flow:orphans``
    并盖「首片已入库」标记；后续片缺标记时抛 ``ChunkWaitingError``（consumer 不 ack，等重投）；
    末片（last=1）写入后再按候选清理本轮未再命中的旧流并删 key；批次版本过期直接跳过。
    首片重投时见到候选标记说明首次已重置，直接按增量重放，不覆盖候选。
    """
    started = time.perf_counter()
    batch = decode_batch(fields)
    decode_ms = (time.perf_counter() - started) * 1000
    logger.info("[访问流计时] 设备=%s 批次=%s 分片=%s 流=%d decode=%dms", batch.device_id, batch.batch_id, batch.seq, len(batch.flows), round(decode_ms))

    if client is not None and batch.batch_id is not None and _is_stale_batch(client, batch.device_id, batch.batch_id):
        logger.warning("跳过过期访问流批次: device=%s batch=%s", batch.device_id, batch.batch_id)
        return (0, 0)

    from analysis.policy_expand import prune_empty_flows, reset_device, sync_device, upsert_flows

    if batch.batch_id is None or (batch.seq == 0 and batch.last):
        return sync_device(batch.device_id, batch.flows)
    if batch.seq == 0:
        key = orphans_key(batch.device_id, batch.batch_id)
        if client is not None and client.exists(key):
            client.set(cleared_key(batch.device_id, batch.batch_id), "1", ex=_BATCH_TTL)
            return upsert_flows(batch.flows)
        created, updated, candidate_ids = reset_device(batch.device_id, batch.flows)
        if client is not None:
            client.set(key, encode_candidate_ids(candidate_ids), ex=_BATCH_TTL)
            client.set(cleared_key(batch.device_id, batch.batch_id), "1", ex=_BATCH_TTL)
        else:
            prune_empty_flows(candidate_ids)
        return (created, updated)
    if client is not None and not client.exists(cleared_key(batch.device_id, batch.batch_id)):
        raise ChunkWaitingError(f"设备 {batch.device_id} 批次 {batch.batch_id} 首片尚未入库，暂不处理 seq={batch.seq}")
    created, updated = upsert_flows(batch.flows)
    if batch.last and client is not None:
        key = orphans_key(batch.device_id, batch.batch_id)
        raw = client.get(key)
        if raw is None:
            logger.info("访问流末片无候选标记（可能旧版本首片已直接清理）: device=%s batch=%s", batch.device_id, batch.batch_id)
        else:
            prune_empty_flows(decode_candidate_ids(raw))
            client.delete(key)
    return (created, updated)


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
