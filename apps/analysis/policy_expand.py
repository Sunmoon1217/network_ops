"""策略展开与策略级写库：把 Policy 的 src/dst/service 三个 M2M 展开成访问流并落库。

写库模型（2026-12）：策略签名就是版本，命中表 ``AccessFlowHit`` 带 ``policy_hash``：

- 每条策略独立处理（策略内串行），worker 线程池按策略并发写库；
- 新版本命中先按 ``policy_hash=target`` 批量写入（``INSERT IGNORE``），旧版本命中仍可见；
- 该策略全部流写完后再一次更新 ``AccessFlowPolicy.signature/context`` 切换生效；
- 切换后清理同策略旧 hash 命中（``AccessFlow`` 流表不删，空流由查询过滤）；
- ``AccessFlowPolicy.signature`` 同时是 worker 增量对比的「已应用签名」基线。

键语义、归一规则与增量链路见 handbook/analysis.md
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from itertools import product
from logging import getLogger
from typing import Iterable

from django.db import connection, transaction

from analysis.models import AccessFlow, AccessFlowHit, AccessFlowPolicy, flow_key_hash
from configs.signature import ANY, is_domain_part, object_hash, policy_hash
from configs.signature import ANY_ADDR as ANY_ADDR
from configs.signature import ComboKey as ComboKey
from configs.signature import context_of as _context_of
from configs.signature import device_policies as _device_policies
from configs.signature import dim_parts as _dim_parts
from configs.signature import policy_action as _policy_action
from configs.signature import service_parts as service_parts

logger = getLogger(__name__)

#: 按 key 分块查已存在行时的块大小：OR 出上千个键会把 SQL 撑爆
_CHUNK = 500
#: 命中关系一次 bulk 写入的批量
_HIT_WRITE_BATCH = 2000
#: 清理旧命中/旧版本的批量
_DELETE_BATCH = 2000
#: 空流清理的批量（仅管理/维护工具显式调用）
_PRUNE_CHUNK = 2000
#: 写库每批流条数默认值（运行级配置 ACCESS_FLOW_WRITE_BATCH 可覆盖）
_DEFAULT_WRITE_BATCH = 1000
#: 空流判空用的列（保留给手工清理/兼容）
_KEY_FIELDS = (
    "src_ip",
    "src_prefix",
    "src_range_end",
    "dst_ip",
    "dst_prefix",
    "dst_range_end",
    "protocol",
    "port",
    "port2",
    "service_name",
    "action",
)


@dataclass
class PolicyApplyResult:
    """一条策略写库结果。"""

    flows: int = 0
    created_flows: int = 0
    hits: int = 0
    applied: bool = True


def _source_parts(policy) -> list:
    """源地址维度：域名不合法（源侧不支持域名），过滤后为空则整条策略不展开。

    源地址组本身为空时仍按旧的 any 兜底；非空但成员全是域名/解析不出时返回空列表，
    由调用方跳过（不能放大成任意源）。
    """
    books = list(policy.source_addresses.all())
    parts = _dim_parts(books)
    if not books or not any(is_domain_part(part) for part in parts):
        return parts
    ip_parts = [part for part in parts if not is_domain_part(part)]
    if not ip_parts:
        logger.warning("策略 %s(%s) 源地址仅含域名，已跳过展开", policy.pk, policy.policy_id)
        return []
    logger.warning("策略 %s(%s) 源地址含域名成员，已忽略域名部分", policy.pk, policy.policy_id)
    return ip_parts


def iter_policy_flows(policy):
    """一条策略 → 流式笛卡尔积；逐条产出 ``{"key", "contexts"}``，不整批物化。"""
    sources = _source_parts(policy)
    if not sources:
        return
    destinations = _dim_parts(policy.destination_addresses.all())
    services = list(dict.fromkeys(service_parts(s) for s in policy.services.all())) or [(ANY, "", "", "")]

    context_key = f"{policy.device_id}:{policy.pk}"
    context = _context_of(policy)
    action = _policy_action(policy)
    for source, destination, service in product(sources, destinations, services):
        yield {"key": (*source, *destination, *service, action), "contexts": {context_key: context}}


def expand_policy(policy) -> list[dict]:
    """一条策略 → 笛卡尔积展开结果列表（测试 / 小规模调用；流式写库用 iter_policy_flows）。"""
    return list(iter_policy_flows(policy))


def iter_device_flows(device):
    """一台设备 → 逐策略流式展开的流条目（兼容/诊断用，不整机合并）。"""
    for policy in _device_policies(device):
        yield from iter_policy_flows(policy)


def iter_selected_flows(device, policy_pks: Iterable[int]):
    """只展开指定 pk 的策略（测试 / 增量工具用）。"""
    pks = list(dict.fromkeys(policy_pks))
    if not pks:
        return
    for policy in _device_policies(device).filter(pk__in=pks):
        yield from iter_policy_flows(policy)


def collect_device_flows(device) -> list[dict]:
    """一台设备的全部策略 → 按唯一键聚合后的展开结果（测试 / 诊断用）。"""
    started = time.perf_counter()
    policy_list = list(_device_policies(device))
    query_ms = (time.perf_counter() - started) * 1000

    merged: dict[ComboKey, dict] = {}
    expand_started = time.perf_counter()
    for policy in policy_list:
        for flow in iter_policy_flows(policy):
            key: ComboKey = flow["key"]
            bucket = merged.setdefault(key, {"key": key, "contexts": {}})
            bucket["contexts"].update(flow["contexts"])
    expand_ms = (time.perf_counter() - expand_started) * 1000
    logger.info(
        "[访问流计时] 设备=%s 策略=%d 组合=%d 查询=%dms 展开=%dms",
        device.hostname,
        len(policy_list),
        len(merged),
        round(query_ms),
        round(expand_ms),
    )
    return list(merged.values())


def _flow_from_key(key: ComboKey) -> AccessFlow:
    return AccessFlow(
        key_hash=flow_key_hash(key),
        src_ip=key[0],
        src_prefix=key[1],
        src_range_end=key[2],
        dst_ip=key[3],
        dst_prefix=key[4],
        dst_range_end=key[5],
        protocol=key[6],
        port=key[7],
        port2=key[8],
        service_name=key[9],
        action=key[10],
    )


def _existing_flow_hashes(flow_hashes: Iterable[str]) -> set[str]:
    """按 ``key_hash`` 批量查已存在的流行（单列 IN，只取一列，不回查自增 id）。"""
    existing: set[str] = set()
    hashes = list(dict.fromkeys(flow_hashes))
    for start in range(0, len(hashes), _CHUNK):
        chunk = hashes[start : start + _CHUNK]
        existing.update(AccessFlow.objects.filter(key_hash__in=chunk).values_list("key_hash", flat=True))
    return existing


def _is_retryable_db_error(exc: Exception) -> bool:
    """并发唯一索引/范围删除常见死锁与锁等待（MySQL 1213/1205、PG 40001/40P01）可重试。"""
    from django.db import OperationalError

    if not isinstance(exc, OperationalError):
        return False
    text = str(exc).lower()
    return any(marker in text for marker in ("deadlock", "lock wait timeout", "database is locked", "could not serialize", "40001", "40p01", "1213", "1205"))


def _with_db_retry(func, attempts: int = 3):
    """对可重试的数据库死锁/锁等待做短退避重试（事务已整体回滚，调用方重入即可）。"""
    for attempt in range(attempts):
        try:
            return func()
        except Exception as exc:  # noqa: BLE001 - 只重试明确可重试的 DB 异常
            if attempt == attempts - 1 or not _is_retryable_db_error(exc):
                raise
            time.sleep(0.05 * (attempt + 1))
    raise AssertionError("unreachable")


def _ensure_flow_keys(keys: Iterable[ComboKey]) -> tuple[dict[ComboKey, str], int]:
    """确保本批流键都有 ``AccessFlow`` 行，返回 ``({key: key_hash}, 新建行数)``。"""
    unique = list(dict.fromkeys(keys))
    flow_keys = {key: flow_key_hash(key) for key in unique}
    existing = _existing_flow_hashes(flow_keys.values())
    created_keys = [key for key in unique if flow_keys[key] not in existing]
    for start in range(0, len(created_keys), _CHUNK):
        chunk = created_keys[start : start + _CHUNK]
        AccessFlow.objects.bulk_create([_flow_from_key(key) for key in chunk], batch_size=_CHUNK, ignore_conflicts=True)
    return flow_keys, len(created_keys)


def _hit_identity(context_key: str, context: dict) -> tuple[int, int]:
    """上下文的 ``(device_id, policy_pk)``；缺字段时回退解析 contexts 键 ``device:policy``。"""
    device_value = context.get("device_id")
    policy_value = context.get("policy_pk")
    if device_value is None or policy_value is None:
        try:
            device_raw, policy_raw = str(context_key).split(":", 1)
            device_value = device_value if device_value is not None else int(device_raw)
            policy_value = policy_value if policy_value is not None else int(policy_raw)
        except (TypeError, ValueError):
            raise ValueError(f"访问流上下文缺少设备/策略标识: {context_key!r}") from None
    try:
        return int(device_value), int(policy_value)
    except (TypeError, ValueError):
        raise ValueError(f"访问流上下文缺少设备/策略标识: {context_key!r}") from None


def _merge_flows(flows: Iterable[dict]) -> dict[ComboKey, dict]:
    """同批按流键聚合 contexts；同一键后出现的 context 覆盖先出现的。"""
    merged: dict[ComboKey, dict] = {}
    for flow in flows:
        key: ComboKey = tuple(flow["key"])  # type: ignore[assignment]
        bucket = merged.setdefault(key, {"key": key, "contexts": {}})
        bucket["contexts"].update(flow["contexts"])
    return merged


def _write_batch_size() -> int:
    """每批写入流条数（运行级配置；非法值回落默认）。"""
    from core import config

    try:
        value = config.get_int("ACCESS_FLOW_WRITE_BATCH")
    except Exception:
        return _DEFAULT_WRITE_BATCH
    return value if value > 0 else _DEFAULT_WRITE_BATCH


def _ensure_policy_row(device_id: int, policy_pk: int) -> AccessFlowPolicy:
    """取/建策略上下文行；新建行先以空 signature/context 占位，切换时才生效。"""
    row, _created = AccessFlowPolicy.objects.get_or_create(
        device_id=device_id,
        policy_pk=policy_pk,
        defaults={"context": {}, "signature": ""},
    )
    return row


def _mark_has_hit_true(flow_keys: Iterable[str]) -> None:
    """把一批流的 ``has_hit`` 置 True（命中写入并切换生效后调用）。"""
    keys = list(dict.fromkeys(str(key) for key in flow_keys if key))
    for start in range(0, len(keys), _DELETE_BATCH):
        chunk = keys[start : start + _DELETE_BATCH]
        AccessFlow.objects.filter(key_hash__in=chunk, has_hit=False).update(has_hit=True)


def _refresh_has_hit(flow_keys: Iterable[str]) -> None:
    """命中删除后把已无命中的流 ``has_hit`` 回落 False（仍被其他命中引用的保持 True）。"""
    keys = list(dict.fromkeys(str(key) for key in flow_keys if key))
    for start in range(0, len(keys), _DELETE_BATCH):
        chunk = keys[start : start + _DELETE_BATCH]
        AccessFlow.objects.filter(key_hash__in=chunk, hits__isnull=True, has_hit=True).update(has_hit=False)


def _refresh_policy_has_hit(policy_id: int, policy_hash: str) -> None:
    """把某策略当前版本命中涉及流的 ``has_hit`` 置 True（切换生效后调用）。"""
    keys = list(AccessFlowHit.objects.filter(policy_id=policy_id, policy_hash=policy_hash).values_list("flow_key_id", flat=True).distinct())
    for start in range(0, len(keys), 5000):
        _mark_has_hit_true(keys[start : start + 5000])


def _delete_hits_matching(policy_id: int, policy_hash: str) -> int:
    """分批删除某策略某 hash 的命中行并刷新流 has_hit，返回删除数。"""
    deleted = 0
    while True:
        rows = list(AccessFlowHit.objects.filter(policy_id=policy_id, policy_hash=policy_hash).values_list("pk", "flow_key_id")[:_DELETE_BATCH])
        if not rows:
            break
        ids = [row[0] for row in rows]
        keys = [row[1] for row in rows]
        with transaction.atomic():
            count, _detail = AccessFlowHit.objects.filter(pk__in=ids).delete()
            _refresh_has_hit(keys)
        deleted += count or len(ids)
    return deleted


def _delete_old_hits(policy_id: int, current_hash: str) -> int:
    """切换成功后分批清理该策略旧 hash 的命中（只删命中，不删流），并刷新流 has_hit。"""
    deleted = 0
    while True:
        rows = list(AccessFlowHit.objects.filter(policy_id=policy_id).exclude(policy_hash=current_hash).values_list("pk", "flow_key_id")[:_DELETE_BATCH])
        if not rows:
            break
        ids = [row[0] for row in rows]
        keys = [row[1] for row in rows]
        with transaction.atomic():
            count, _detail = AccessFlowHit.objects.filter(pk__in=ids).delete()
            _refresh_has_hit(keys)
        deleted += count or len(ids)
    return deleted


def _stale_signature(device_id: int, policy_pk: int, target_signature: str, policy) -> bool:
    """目标签名已不是 configs 当前签名（配置在执行期间又变）→ 视为过期。

    升级存量设备没有 ConfigSignature 行时回退按当前传入策略模型算 hash（与 worker
    回退口径一致），避免所有策略被误判过期。
    """
    from configs.signature import current_policy_signature

    current = current_policy_signature(device_id, policy_pk)
    if current is None:
        current = policy_hash(policy)
    return current != target_signature


def apply_policy(
    device,
    policy,
    target_signature: str,
    *,
    check_current: bool = True,
    batch_size: int | None = None,
) -> PolicyApplyResult:
    """把一条策略的展开结果按 ``target_signature`` 版本写入访问流（策略级原子切换）。

    先按流批量写入新 hash 的命中（旧版本命中保持可见），全部写完后原子更新
    ``AccessFlowPolicy.signature/context`` 切到新版本，再分批清理同策略旧 hash 命中。
    若 ``check_current=True`` 且目标签名已落后于 configs 当前签名，则放弃切换并清理本次
    写入的新 hash 命中（留给后续任务按新签名重建）。

    Returns:
        ``PolicyApplyResult``（写入流数、新建流数、命中数、是否已应用）。
    """
    device_id = device.pk
    policy_pk = policy.pk
    context = _context_of(policy)
    row = _ensure_policy_row(device_id, policy_pk)
    target = str(target_signature or "")
    batch = batch_size or _write_batch_size()
    started = time.perf_counter()

    flow_keys: list[ComboKey] = []
    total_flows = 0
    created_flows = 0
    total_hits = 0

    def write_batch(keys: list[ComboKey]) -> tuple[int, int]:
        with transaction.atomic():
            key_map, created = _ensure_flow_keys(keys)
            hashes = list(dict.fromkeys(key_map.values()))
            rows = [AccessFlowHit(flow_key_id=digest, policy_id=row.pk, policy_hash=target) for digest in hashes]
            if rows:
                AccessFlowHit.objects.bulk_create(rows, batch_size=_HIT_WRITE_BATCH, ignore_conflicts=True)
            return created, len(rows)

    def flush(keys: list[ComboKey]) -> None:
        nonlocal created_flows, total_hits
        if not keys:
            return
        created, hits = _with_db_retry(lambda: write_batch(keys))
        created_flows += created
        total_hits += hits

    for flow in iter_policy_flows(policy):
        key: ComboKey = flow["key"]
        flow_keys.append(key)
        total_flows += 1
        if len(flow_keys) >= batch:
            flush(flow_keys)
            flow_keys = []
    if flow_keys or total_flows == 0:
        flush(flow_keys)

    if check_current and _stale_signature(device_id, policy_pk, target, policy):
        _delete_hits_matching(row.pk, target)
        logger.info("[访问流计时] 策略=%s 目标签名已过期，跳过切换（清理新版本命中）", policy_pk)
        return PolicyApplyResult(flows=total_flows, created_flows=created_flows, hits=total_hits, applied=False)

    with transaction.atomic():
        AccessFlowPolicy.objects.filter(pk=row.pk).update(signature=target, context=context)
        _refresh_policy_has_hit(row.pk, target)
        deleted_hits = _delete_old_hits(row.pk, target)
    logger.info(
        "[访问流计时] 策略写库 设备=%s 策略=%s 流=%d 新建流=%d 命中=%d 清旧命中=%d 耗时=%dms",
        device.hostname,
        policy_pk,
        total_flows,
        created_flows,
        total_hits,
        deleted_hits,
        round((time.perf_counter() - started) * 1000),
    )
    return PolicyApplyResult(flows=total_flows, created_flows=created_flows, hits=total_hits, applied=True)


def delete_policy_state(device_id: int, policy_pks: Iterable[int]) -> tuple[int, int]:
    """删除一组策略的命中与上下文快照（流不删，空流交给查询过滤），返回 ``(删命中, 删快照)``。"""
    pks = list(dict.fromkeys(int(pk) for pk in policy_pks))
    if not pks:
        return (0, 0)
    deleted_hits = 0
    deleted_policies = 0
    with transaction.atomic():
        while True:
            rows = list(AccessFlowHit.objects.filter(policy__device_id=device_id, policy__policy_pk__in=pks).values_list("pk", "flow_key_id")[:_DELETE_BATCH])
            if not rows:
                break
            ids = [row[0] for row in rows]
            keys = [row[1] for row in rows]
            count, _detail = AccessFlowHit.objects.filter(pk__in=ids).delete()
            deleted_hits += count or len(ids)
            _refresh_has_hit(keys)
        count, _detail = AccessFlowPolicy.objects.filter(device_id=device_id, policy_pk__in=pks).delete()
        deleted_policies = count or len(pks)
    return deleted_hits, deleted_policies


def remove_device_context(device_id: int) -> int:
    """删掉一台设备的全部命中关系与策略快照（流不删），返回受影响行数。"""
    started = time.perf_counter()
    pks = list(AccessFlowPolicy.objects.filter(device_id=device_id).values_list("policy_pk", flat=True))
    deleted_hits, deleted_policies = delete_policy_state(device_id, pks)
    logger.info(
        "[访问流计时] 摘残留 设备=%d 删除命中=%d 删除策略=%d 耗时=%dms",
        device_id,
        deleted_hits,
        deleted_policies,
        round((time.perf_counter() - started) * 1000),
    )
    return deleted_hits + deleted_policies


def prune_empty_flows(flow_keys: Iterable[str]) -> int:
    """删掉已无命中关系的流行（按 ``key_hash``），返回删除行数（维护工具用，重建链路不再调用）。"""
    keys = list(dict.fromkeys(flow_keys))
    if not keys:
        return 0
    started = time.perf_counter()
    deleted = 0
    with transaction.atomic():
        for start in range(0, len(keys), _PRUNE_CHUNK):
            chunk = keys[start : start + _PRUNE_CHUNK]
            orphans = list(AccessFlow.objects.filter(key_hash__in=chunk, hits__isnull=True).values_list("key_hash", flat=True))
            if orphans:
                AccessFlow.objects.filter(key_hash__in=orphans).delete()
                deleted += len(orphans)
    logger.info(
        "[访问流计时] 清空流 候选=%d 删除=%d 耗时=%dms",
        len(keys),
        deleted,
        round((time.perf_counter() - started) * 1000),
    )
    return deleted


def upsert_flows(flows: Iterable[dict]) -> tuple[int, int]:
    """兼容旧调用方的直接写入（测试/种子数据）：按旧 contexts 格式写最优键与命中。

    新链路使用 ``apply_policy``；这里为旧种子/API 测试保留最小实现，签名从 context
    派生（与真实策略签名无关），返回 ``(新建流数, 0)``。
    """
    merged = _merge_flows(flows)
    if not merged:
        return (0, 0)
    contexts: dict[tuple[int, int], dict] = {}
    for bucket in merged.values():
        for context_key, context in bucket["contexts"].items():
            contexts[_hit_identity(context_key, context)] = context
    policy_map: dict[tuple[int, int], tuple[int, str]] = {}
    for (device_id, policy_pk), context in contexts.items():
        signature = object_hash("legacy_policy", context)
        row, created = AccessFlowPolicy.objects.get_or_create(
            device_id=device_id,
            policy_pk=policy_pk,
            defaults={"context": context, "signature": signature},
        )
        if not created and not row.signature:
            row.signature = signature
            row.context = context
            row.save(update_fields=["signature", "context"])
        policy_map[(device_id, policy_pk)] = (row.pk, row.signature or signature)
    key_map, created_flows = _ensure_flow_keys(merged.keys())
    hit_rows: list[AccessFlowHit] = []
    seen: set[tuple[str, int, str]] = set()
    for key, bucket in merged.items():
        digest = key_map[key]
        for context_key, context in bucket["contexts"].items():
            device_id, policy_pk = _hit_identity(context_key, context)
            policy_id, signature = policy_map[(device_id, policy_pk)]
            identity = (digest, policy_id, signature)
            if identity in seen:
                continue
            seen.add(identity)
            hit_rows.append(AccessFlowHit(flow_key_id=digest, policy_id=policy_id, policy_hash=signature))
    if hit_rows:
        AccessFlowHit.objects.bulk_create(hit_rows, batch_size=_HIT_WRITE_BATCH, ignore_conflicts=True)
        _mark_has_hit_true(key_map.values())
    return (created_flows, 0)


def rebuild_device(device) -> tuple[int, int]:
    """一台设备的完整重建（同步、进程内，``--sync`` / 测试入口）。

    逐策略按当前内容签名写入（不校验 ConfigSignature），并删除已不存在的策略快照；
    流表不清理，返回 ``(新建流数, 0)``。
    """
    started = time.perf_counter()
    policies = list(_device_policies(device))
    hashes = {policy.pk: policy_hash(policy) for policy in policies}
    created_total = 0
    for policy in policies:
        result = apply_policy(device, policy, hashes[policy.pk], check_current=False)
        created_total += result.created_flows
    stale_pks = list(AccessFlowPolicy.objects.filter(device_id=device.pk).exclude(policy_pk__in=list(hashes)).values_list("policy_pk", flat=True))
    if stale_pks:
        delete_policy_state(device.pk, stale_pks)
    logger.info(
        "设备 %s AccessFlow 重建完成: 策略=%d 新建流=%d 耗时=%dms",
        device.hostname,
        len(policies),
        created_total,
        round((time.perf_counter() - started) * 1000),
    )
    return (created_total, 0)


def _close_thread_connection() -> None:
    """线程结束前释放 Django 线程局部 DB 连接（thread pool 场景）。"""
    connection.close()
