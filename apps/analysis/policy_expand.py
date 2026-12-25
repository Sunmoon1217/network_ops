"""策略展开与策略级写库：把 Policy 的 src/dst/service 三个 M2M 展开成访问流并落库。

写库模型（2026-12）：策略签名就是版本，命中表 ``AccessFlowHit`` 带 ``policy_hash``：

- 已变化策略的展开结果**跨策略合并成固定大小分片**（``ACCESS_FLOW_SHARD_SIZE`` 个流键/
  片，片内可含多条策略），每片一个事务批量写流行与命中，减少逐策略小批量的 IO；
- 新版本命中先按 ``policy_hash=target`` 批量写入（``INSERT IGNORE``），旧版本命中仍可见；
- 全部分片写完后批量切换每条策略的 ``AccessFlowPolicy.signature/context``；
- 切换后批量清理旧 hash 命中（``AccessFlow`` 流表不删，空流由查询过滤）；
- ``AccessFlowPolicy.signature`` 同时是 worker 增量对比的「已应用签名」基线。

键语义、归一规则与增量链路见 handbook/analysis.md
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from itertools import product
from logging import getLogger
from typing import Iterable

from django.db import connection, transaction
from django.db.models import F, Q

from analysis.models import AccessFlow, AccessFlowHit, AccessFlowPolicy, flow_key_hash
from configs.signature import ANY, current_policy_signatures, is_domain_part, object_hash, policy_hash
from configs.signature import ANY_ADDR as ANY_ADDR
from configs.signature import ComboKey as ComboKey
from configs.signature import context_of as _context_of
from configs.signature import device_policies as _device_policies
from configs.signature import dim_parts as _dim_parts
from configs.signature import policy_action as _policy_action
from configs.signature import service_parts as service_parts

logger = getLogger(__name__)

#: 按 key 分块查已存在流时的块大小（5000 个占位符在 MySQL/PG 上限内）
_CHUNK = 5000
#: 流行一次 bulk 写入的批量（流列多，2000 行接近 MySQL 占位符上限）
_FLOW_WRITE_BATCH = 2000
#: 命中关系一次 bulk 写入的批量
_HIT_WRITE_BATCH = 5000
#: 清理旧命中/刷新 has_hit 的批量
_DELETE_BATCH = 5000
#: 清理旧命中时一批处理的策略行数（Q OR 条件不宜无限拼）
_CLEANUP_POLICY_BATCH = 50
#: 空流清理的批量（仅管理/维护工具显式调用）
_PRUNE_CHUNK = 2000
#: 写库分片默认流键数（运行级配置 ACCESS_FLOW_SHARD_SIZE 可覆盖）
_DEFAULT_WRITE_BATCH = 5000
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


@dataclass
class PoliciesApplyResult:
    """一批策略（跨策略分片）写库结果。"""

    flows: int = 0
    created_flows: int = 0
    hits: int = 0
    switched: int = 0
    stale: int = 0
    deleted_hits: int = 0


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
        existing.update(AccessFlow.objects.filter(key_hash__in=chunk).order_by().values_list("key_hash", flat=True))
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
            logger.warning("数据库可重试错误（第 %d/%d 次）: %s", attempt + 1, attempts, exc)
            time.sleep(0.05 * (attempt + 1))
    raise AssertionError("unreachable")


def _ensure_flow_keys(keys: Iterable[ComboKey]) -> tuple[dict[ComboKey, str], int]:
    """确保本批流键都有 ``AccessFlow`` 行，返回 ``({key: key_hash}, 新建行数)``。

    按 ``key_hash`` 排序后再查/写，批量插入落在唯一索引连续区间，避免随机页写入。
    """
    unique = list(dict.fromkeys(keys))
    flow_keys = {key: flow_key_hash(key) for key in unique}
    unique.sort(key=flow_keys.__getitem__)
    existing = _existing_flow_hashes(flow_keys[key] for key in unique)
    created_keys = [key for key in unique if flow_keys[key] not in existing]
    for start in range(0, len(created_keys), _FLOW_WRITE_BATCH):
        chunk = created_keys[start : start + _FLOW_WRITE_BATCH]
        AccessFlow.objects.bulk_create([_flow_from_key(key) for key in chunk], batch_size=_FLOW_WRITE_BATCH, ignore_conflicts=True)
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
        value = config.get_int("ACCESS_FLOW_SHARD_SIZE")
    except Exception:
        return _DEFAULT_WRITE_BATCH
    return value if value > 0 else _DEFAULT_WRITE_BATCH


def _ensure_policy_rows(device_id: int, policy_pks: Iterable[int]) -> dict[int, AccessFlowPolicy]:
    """批量取/建策略上下文行；新建行先以空 signature/context 占位。"""
    pks = list(dict.fromkeys(int(pk) for pk in policy_pks))
    if not pks:
        return {}
    rows = {row.policy_pk: row for row in AccessFlowPolicy.objects.filter(device_id=device_id, policy_pk__in=pks)}
    missing = [pk for pk in pks if pk not in rows]
    if missing:
        AccessFlowPolicy.objects.bulk_create(
            [AccessFlowPolicy(device_id=device_id, policy_pk=pk, context={}, signature="") for pk in missing],
            batch_size=500,
            ignore_conflicts=True,
        )
        rows = {row.policy_pk: row for row in AccessFlowPolicy.objects.filter(device_id=device_id, policy_pk__in=pks)}
    return rows


def _write_threads() -> int:
    """写库分片并发线程数（运行级配置；非法值回落 4）。"""
    from core import config

    try:
        value = config.get_int("ACCESS_FLOW_WRITE_THREADS")
    except Exception:
        return 4
    return value if value > 0 else 4


def _mark_has_hit_true(flow_keys: Iterable[str]) -> None:
    """把一批流的 ``has_hit`` 置 True（命中写入并切换生效后调用）。"""
    keys = list(dict.fromkeys(str(key) for key in flow_keys if key))
    for start in range(0, len(keys), _DELETE_BATCH):
        chunk = keys[start : start + _DELETE_BATCH]
        AccessFlow.objects.filter(key_hash__in=chunk, has_hit=False).update(has_hit=True)


def _refresh_has_hit(flow_keys: Iterable[str]) -> None:
    """命中删除后把已无命中的流 ``has_hit`` 回落 False（仍被其他命中引用的保持 True）。

    拆成「取 has_hit=True 的流 → 查仍存在的命中 → 只更新无命中的流」三步纯索引查询：
    原先 ``hits__isnull=True`` 的 UPDATE 会生成 LEFT JOIN 子查询，百万命中下非常慢。
    """
    keys = list(dict.fromkeys(str(key) for key in flow_keys if key))
    for start in range(0, len(keys), _DELETE_BATCH):
        chunk = keys[start : start + _DELETE_BATCH]
        marked = set(AccessFlow.objects.filter(key_hash__in=chunk, has_hit=True).order_by().values_list("key_hash", flat=True))
        if not marked:
            continue
        referenced = set(AccessFlowHit.objects.filter(flow_key_id__in=marked).order_by().values_list("flow_key_id", flat=True))
        orphans = list(marked - referenced)
        for sub in range(0, len(orphans), _DELETE_BATCH):
            AccessFlow.objects.filter(key_hash__in=orphans[sub : sub + _DELETE_BATCH], has_hit=True).update(has_hit=False)


def _mark_switched_has_hit(policy_ids: list[int]) -> None:
    """切换生效后按命中子查询一次把相关流 has_hit 置 True（只碰尚未标记的行）。"""
    if not policy_ids:
        return
    matching = AccessFlowHit.objects.filter(policy_id__in=policy_ids).filter(policy_hash=F("policy__signature")).values("flow_key_id")
    AccessFlow.objects.filter(has_hit=False, key_hash__in=matching).update(has_hit=True)


def _delete_hits_version(policy_id: int, policy_hash: str) -> int:
    """删除某策略某版本命中的全部行（过期目标版本清理；不涉及 has_hit 刷新）。"""
    deleted = 0
    while True:
        ids = list(AccessFlowHit.objects.filter(policy_id=policy_id, policy_hash=policy_hash).values_list("pk", flat=True)[:_DELETE_BATCH])
        if not ids:
            break
        count, _detail = AccessFlowHit.objects.filter(pk__in=ids).delete()
        deleted += count or len(ids)
    return deleted


def _delete_old_hits_for_rows(rows: list[AccessFlowPolicy]) -> int:
    """切换后分批清理一组策略的旧版本命中（只删命中、不删流），返回删除数。"""
    deleted = 0
    for start in range(0, len(rows), _CLEANUP_POLICY_BATCH):
        group = rows[start : start + _CLEANUP_POLICY_BATCH]
        group_ids = [row.pk for row in group]
        keep = Q()
        for row in group:
            keep |= Q(policy_id=row.pk, policy_hash=row.signature)
        queryset = AccessFlowHit.objects.filter(policy_id__in=group_ids).exclude(keep)
        while True:
            hits = list(queryset.values_list("pk", "flow_key_id")[:_DELETE_BATCH])
            if not hits:
                break
            ids = [item[0] for item in hits]
            keys = [item[1] for item in hits]
            with transaction.atomic():
                count, _detail = AccessFlowHit.objects.filter(pk__in=ids).delete()
                _refresh_has_hit(keys)
            deleted += count or len(ids)
    return deleted


def _clear_hits_for_policy_ids(policy_ids: Iterable[int]) -> int:
    """清空一组策略行的全部命中并刷新受影响流的 has_hit，返回删除数（强制重建先清后写）。"""
    ids = list(dict.fromkeys(int(policy_id) for policy_id in policy_ids))
    deleted = 0
    for start in range(0, len(ids), _CLEANUP_POLICY_BATCH):
        group = ids[start : start + _CLEANUP_POLICY_BATCH]
        while True:
            hits = list(AccessFlowHit.objects.filter(policy_id__in=group).values_list("pk", "flow_key_id")[:_DELETE_BATCH])
            if not hits:
                break
            pks = [item[0] for item in hits]
            keys = [item[1] for item in hits]
            with transaction.atomic():
                count, _detail = AccessFlowHit.objects.filter(pk__in=pks).delete()
                _refresh_has_hit(keys)
            deleted += count or len(pks)
    return deleted


def _write_shard(rows_by_pk: dict[int, AccessFlowPolicy], targets: dict[int, str], shard: dict[ComboKey, list[int]], *, mark_hits: bool = False) -> tuple[int, int]:
    """一个分片：批量确保流行存在 + 批量写各策略命中（同一事务，按 key_hash 排序写入）。"""
    keys = list(shard.keys())
    with transaction.atomic():
        key_map, created = _ensure_flow_keys(keys)
        hit_rows = [
            AccessFlowHit(flow_key_id=key_map[key], policy_id=rows_by_pk[policy_pk].pk, policy_hash=targets[policy_pk])
            for key, policy_pks in sorted(shard.items(), key=lambda item: key_map[item[0]])
            for policy_pk in sorted(policy_pks)
        ]
        if hit_rows:
            AccessFlowHit.objects.bulk_create(hit_rows, batch_size=_HIT_WRITE_BATCH, ignore_conflicts=True)
        if mark_hits:
            _mark_has_hit_true(key_map.values())
    return created, len(hit_rows)


def _write_shard_inline(rows_by_pk: dict[int, AccessFlowPolicy], targets: dict[int, str], shard: dict[ComboKey, list[int]], *, mark_hits: bool = False) -> tuple[int, int]:
    return _with_db_retry(lambda: _write_shard(rows_by_pk, targets, shard, mark_hits=mark_hits))


def _write_shard_threaded(rows_by_pk: dict[int, AccessFlowPolicy], targets: dict[int, str], shard: dict[ComboKey, list[int]], *, mark_hits: bool = False) -> tuple[int, int]:
    try:
        return _with_db_retry(lambda: _write_shard(rows_by_pk, targets, shard, mark_hits=mark_hits))
    finally:
        connection.close()


def apply_policies(
    device,
    policies: Iterable,
    targets: dict[int, str],
    *,
    check_current: bool = True,
    batch_size: int | None = None,
    threads: int | None = None,
    reset: bool = False,
) -> PoliciesApplyResult:
    """把一批策略按跨策略分片写入/收敛到访问流，最后批量切换签名。

    展开流式进行，按 ``ACCESS_FLOW_SHARD_SIZE`` 个流键合并成片（片内可含多条策略），
    每片一个事务批量写流行与命中（按 key_hash 排序）；首片同步写（小任务/单事务测试不启
    线程池），后续片按 ``ACCESS_FLOW_WRITE_THREADS`` 并发写。全部片写完后校验各自目标
    签名（过期策略不切换并清掉本次新 hash 命中），批量更新 ``signature/context``，再批量
    清理旧版本命中。

    ``reset=True``（强制重建 / ``--sync``）：已应用签名与目标相同的策略走**差异收敛**——
    读出该策略现有目标版本命中键，与新展开逐键比较，只写新增命中、删多余命中（全量不变
    时零写入）；签名不同的策略仍按新建版本写入、切换后清旧命中。
    """
    policy_list = list(policies)
    if not policy_list:
        return PoliciesApplyResult()
    device_id = device.pk
    target_map = {int(pk): str(sig or "") for pk, sig in targets.items()}
    batch = batch_size or _write_batch_size()
    worker_threads = _write_threads() if threads is None else threads
    started = time.perf_counter()
    logger.info(
        "[访问流计时] 分片写库开始 设备=%s 策略=%d 片大小=%d 线程=%d",
        device.hostname,
        len(policy_list),
        batch,
        worker_threads,
    )

    rows_by_pk = _ensure_policy_rows(device_id, [policy.pk for policy in policy_list])
    diff_policies: list = []
    write_policies: list = []
    for policy in policy_list:
        row = rows_by_pk[policy.pk]
        target = target_map.get(policy.pk, "")
        if reset and row.signature and row.signature == target:
            diff_policies.append(policy)
        else:
            write_policies.append(policy)

    shard: dict[ComboKey, list[int]] = {}
    pair_count = 0
    total_flows = 0
    created_flows = 0
    total_hits = 0
    pool = None
    in_flight: dict = {}
    first_written = False
    shard_no = 0

    def log_shard_done(number: int, key_count: int, created: int, hits: int, shard_started: float) -> None:
        logger.info(
            "[访问流计时] 分片 #%d 完成 设备=%s 键=%d 新建流=%d 命中=%d 耗时=%dms 累计=%dms",
            number,
            device.hostname,
            key_count,
            created,
            hits,
            round((time.perf_counter() - shard_started) * 1000),
            round((time.perf_counter() - started) * 1000),
        )

    def drain_one() -> None:
        nonlocal created_flows, total_hits
        future = next(as_completed(in_flight))
        meta = in_flight.pop(future)
        try:
            created, hits = future.result()
        except Exception as exc:
            logger.error(
                "[访问流计时] 分片 #%d 失败 设备=%s 键=%d 耗时=%dms 错误=%s",
                meta["number"],
                device.hostname,
                meta["keys"],
                round((time.perf_counter() - meta["started"]) * 1000),
                exc,
            )
            raise
        created_flows += created
        total_hits += hits
        log_shard_done(meta["number"], meta["keys"], created, hits, meta["started"])

    def drain_all() -> None:
        while in_flight:
            drain_one()

    def flush(current_shard: dict[ComboKey, list[int]], current_pairs: int, *, mark_hits: bool = False) -> None:
        nonlocal created_flows, total_hits, pool, first_written, shard_no
        if not current_shard:
            return
        shard_no += 1
        keys = len(current_shard)
        shard_started = time.perf_counter()
        logger.info(
            "[访问流计时] 分片 #%d 开始 设备=%s 键=%d 命中对=%d 累计流=%d 累计=%dms",
            shard_no,
            device.hostname,
            keys,
            current_pairs,
            total_flows,
            round((shard_started - started) * 1000),
        )
        args = (rows_by_pk, target_map, current_shard)
        if not first_written or worker_threads <= 1:
            created, hits = _write_shard_inline(*args, mark_hits=mark_hits)
            created_flows += created
            total_hits += hits
            first_written = True
            log_shard_done(shard_no, keys, created, hits, shard_started)
            return
        if pool is None:
            pool = ThreadPoolExecutor(max_workers=worker_threads, thread_name_prefix="af-shard")
        in_flight[pool.submit(_write_shard_threaded, *args, mark_hits=mark_hits)] = {
            "number": shard_no,
            "keys": keys,
            "started": shard_started,
        }
        if len(in_flight) >= worker_threads * 2:
            drain_one()

    def add_to_shard(key: ComboKey, policy_pk: int) -> None:
        nonlocal pair_count
        bucket = shard.get(key)
        if bucket is None:
            shard[key] = [policy_pk]
            pair_count += 1
        elif policy_pk not in bucket:
            bucket.append(policy_pk)
            pair_count += 1

    diff_rows: list[AccessFlowPolicy] = []
    diff_deleted = 0
    diff_started = time.perf_counter()
    successful = False
    try:
        # 1) 强制重建：已应用签名与目标一致的策略走差异收敛（只改不一致的命中）
        for policy in diff_policies:
            policy_pk = policy.pk
            row = rows_by_pk[policy_pk]
            target = target_map[policy_pk]
            old_keys = set(AccessFlowHit.objects.filter(policy_id=row.pk, policy_hash=target).order_by().values_list("flow_key_id", flat=True))
            for flow in iter_policy_flows(policy):
                key: ComboKey = flow["key"]
                total_flows += 1
                digest = flow_key_hash(key)
                if digest in old_keys:
                    old_keys.discard(digest)
                    continue
                add_to_shard(key, policy_pk)
                if len(shard) >= batch or pair_count >= batch:
                    flush(shard, pair_count, mark_hits=True)
                    shard = {}
                    pair_count = 0
            if old_keys:
                stale_keys = list(old_keys)
                for start in range(0, len(stale_keys), _DELETE_BATCH):
                    chunk = stale_keys[start : start + _DELETE_BATCH]
                    count, _detail = AccessFlowHit.objects.filter(policy_id=row.pk, policy_hash=target, flow_key_id__in=chunk).delete()
                    diff_deleted += count or len(chunk)
                    _refresh_has_hit(chunk)
            row.context = _context_of(policy)
            diff_rows.append(row)
        if shard:
            flush(shard, pair_count, mark_hits=True)
            shard = {}
            pair_count = 0
        drain_all()
        diff_hits = total_hits
        if diff_policies:
            logger.info(
                "[访问流计时] 强制重建差异完成 设备=%s 策略=%d 流=%d 新增命中=%d 删除命中=%d 耗时=%dms",
                device.hostname,
                len(diff_policies),
                total_flows,
                diff_hits,
                diff_deleted,
                round((time.perf_counter() - diff_started) * 1000),
            )
        diff_hit_count = diff_hits

        # 2) 变化/新建策略：按新版本 hash 分片写入，旧版本命中保留到切换后清理
        for policy in write_policies:
            policy_pk = policy.pk
            for flow in iter_policy_flows(policy):
                key: ComboKey = flow["key"]
                total_flows += 1
                add_to_shard(key, policy_pk)
                if len(shard) >= batch or pair_count >= batch:
                    flush(shard, pair_count)
                    shard = {}
                    pair_count = 0
        if shard:
            flush(shard, pair_count)
            shard = {}
            pair_count = 0
        logger.info(
            "[访问流计时] 分片展开完成 设备=%s 流=%d 分片=%d 剩余分片=%d 耗时=%dms",
            device.hostname,
            total_flows,
            shard_no,
            len(in_flight),
            round((time.perf_counter() - started) * 1000),
        )
        drain_all()
        logger.info(
            "[访问流计时] 分片全部完成 设备=%s 新建流=%d 新写命中=%d 耗时=%dms，开始切换签名",
            device.hostname,
            created_flows,
            total_hits - diff_hit_count,
            round((time.perf_counter() - started) * 1000),
        )
        successful = True
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=not successful)

    latest = current_policy_signatures(device_id) if check_current else {}
    valid_rows: list[AccessFlowPolicy] = []
    cleanup_rows: list[AccessFlowPolicy] = []
    stale_rows: list[tuple[AccessFlowPolicy, str]] = []
    for policy in write_policies:
        row = rows_by_pk[policy.pk]
        target = target_map[policy.pk]
        if check_current:
            current = latest.get(policy.pk)
            if current is None:
                current = policy_hash(policy)
            if current != target:
                stale_rows.append((row, target))
                continue
        previous = row.signature
        row.signature = target
        row.context = _context_of(policy)
        valid_rows.append(row)
        if previous and previous != target:
            cleanup_rows.append(row)

    deleted_hits = diff_deleted
    if valid_rows or diff_rows:
        with transaction.atomic():
            if diff_rows:
                AccessFlowPolicy.objects.bulk_update(diff_rows, ["context"], batch_size=500)
            if valid_rows:
                AccessFlowPolicy.objects.bulk_update(valid_rows, ["signature", "context"], batch_size=500)
                _mark_switched_has_hit([row.pk for row in valid_rows])
        logger.info(
            "[访问流计时] 签名切换完成 设备=%s 切换=%d 差异策略=%d 待清旧命中策略=%d 耗时=%dms",
            device.hostname,
            len(valid_rows),
            len(diff_rows),
            len(cleanup_rows),
            round((time.perf_counter() - started) * 1000),
        )
        deleted_hits += _delete_old_hits_for_rows(cleanup_rows)
    for row, target in stale_rows:
        _delete_hits_version(row.pk, target)

    logger.info(
        "[访问流计时] 设备=%s 分片写库 策略=%d 流=%d 新建流=%d 命中=%d 切换=%d 过期=%d 清旧命中=%d 耗时=%dms",
        device.hostname,
        len(policy_list),
        total_flows,
        created_flows,
        total_hits,
        len(valid_rows) + len(diff_rows),
        len(stale_rows),
        deleted_hits,
        round((time.perf_counter() - started) * 1000),
    )
    return PoliciesApplyResult(
        flows=total_flows,
        created_flows=created_flows,
        hits=total_hits,
        switched=len(valid_rows) + len(diff_rows),
        stale=len(stale_rows),
        deleted_hits=deleted_hits,
    )


def apply_policy(
    device,
    policy,
    target_signature: str,
    *,
    check_current: bool = True,
    batch_size: int | None = None,
) -> PolicyApplyResult:
    """兼容单策略入口：内部走分片写库（线程数固定 1，顺序写）。"""
    result = apply_policies(
        device,
        [policy],
        {policy.pk: target_signature},
        check_current=check_current,
        batch_size=batch_size,
        threads=1,
    )
    return PolicyApplyResult(
        flows=result.flows,
        created_flows=result.created_flows,
        hits=result.hits,
        applied=result.switched > 0,
    )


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
            orphans = list(AccessFlow.objects.filter(key_hash__in=chunk, hits__isnull=True).order_by().values_list("key_hash", flat=True))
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


def rebuild_device(device, *, threads: int | None = None) -> tuple[int, int]:
    """一台设备的完整重建（同步、进程内，``--sync`` / 测试入口）。

    按当前内容签名全量重写（先清旧命中、忽略 ConfigSignature），并删除已不存在的策略
    快照；流表不清理，返回 ``(新建流数, 0)``。``threads=None`` 时用运行级配置。
    """
    started = time.perf_counter()
    policies = list(_device_policies(device))
    hashes = {policy.pk: policy_hash(policy) for policy in policies}
    result = apply_policies(device, policies, hashes, check_current=False, threads=threads, reset=True)
    created_total = result.created_flows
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
