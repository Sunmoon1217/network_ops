"""策略展开与策略级写库：把 Policy 的 src/dst/service 三个 M2M 展开成访问流并落库。

写库模型（2026-12）：按策略分组、组内事务「读旧命中 → 内存 diff → 只写差异再切签名」：

- 待写策略按估计流数降序排列（大策略先开工），再按顺序累加展开流键，凑满
  ``ACCESS_FLOW_SHARD_SIZE`` 个流键切一组（组边界只在策略之间，一条策略的全部命中始终
  落在同一组，超大策略单独成组）；
- 每组一个事务：读本组旧命中 ``(id, flow_key, policy)`` → 与新展开集合内存 diff →
  只删「旧有新无」的多余命中、只插「新有旧无」的命中（``INSERT IGNORE``，按 ``key_hash``
  排序）→ 更新本组 ``AccessFlowPolicy.signature/context``；旧命中与新展开一致（如强制重建
  且内容未变）时删除和插入都为零；
- 事务提交后只对变化的流刷 ``has_hit``（新增命中置 True、删除后无命中的流回落 False）；
- 组间策略互斥，可多线程并发（写线程连接 READ COMMITTED + MySQL 关外键检查）；
  某组失败只影响该组（签名未切换，下次 diff 重做，重放幂等）；
- 目标签名已过期（configs 当前签名又变了）的策略跳过不写，留给下次重建；
- ``AccessFlow`` 流表不删，空流由查询按 ``has_hit`` 过滤；
- ``AccessFlowPolicy.signature`` 同时是 worker 增量对比的「已应用签名」基线。

键语义、归一规则与增量链路见 handbook/analysis.md
"""

from __future__ import annotations

import time
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from itertools import product
from logging import getLogger
from typing import Iterable

from django.db import connection, transaction
from django.db.models import Exists, OuterRef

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

#: 流行一次 bulk 写入的批量（流列多，2000 行接近 MySQL 占位符上限）
_FLOW_WRITE_BATCH = 2000
#: 命中关系一次 bulk 写入的批量
_HIT_WRITE_BATCH = 5000
#: 回落无命中空流 has_hit 的批量
_DELETE_BATCH = 5000
#: 策略快照 bulk_update 批量
_POLICY_UPDATE_BATCH = 500
#: 空流清理的批量（仅管理/维护工具显式调用）
_PRUNE_CHUNK = 2000
#: 写库每组默认流键数（运行级配置 ACCESS_FLOW_SHARD_SIZE 可覆盖）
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
    """一批策略（分组写库）结果。"""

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


def _policy_flow_estimate(policy) -> int:
    """策略展开流数的粗略估计（源成员数 × 目的成员数 × 服务数），只用于把大策略排前调度。

    走 ``device_policies`` 的 prefetch 缓存不额外查库；地址组按 1 个成员计，只求量级正确。
    """
    sources = len(policy.source_addresses.all())
    destinations = len(policy.destination_addresses.all())
    services = len(policy.services.all()) or 1
    return max(1, sources * destinations * services)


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

    按 ``key_hash`` 排序后直接 ``INSERT IGNORE``（不再先查已存在）：已存在的流键被唯一索引
    静默忽略，省掉存在性查询的往返与回传；新建行数用 MySQL ``ROW_COUNT()`` 统计。
    """
    unique = list(dict.fromkeys(keys))
    flow_keys = {key: flow_key_hash(key) for key in unique}
    unique.sort(key=flow_keys.__getitem__)
    created = 0
    for start in range(0, len(unique), _FLOW_WRITE_BATCH):
        chunk = unique[start : start + _FLOW_WRITE_BATCH]
        AccessFlow.objects.bulk_create([_flow_from_key(key) for key in chunk], batch_size=_FLOW_WRITE_BATCH, ignore_conflicts=True)
        if connection.vendor == "mysql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT ROW_COUNT()")
                created += int(cursor.fetchone()[0] or 0)
    return flow_keys, created


def _hit_identity(context_key: str, context: dict) -> tuple[int, int]:
    """上下文的 ``(device_id, policy_pk)``；缺字段时回退解析 contexts 键 ``device:policy``。"""
    device_value = context.get("device_id")
    policy_value = context.get("policy_pk")
    if device_value is None or policy_value is None:
        try:
            device_raw, policy_raw = context_key.split(":", 1)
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
    """写库分组并发线程数（运行级配置；非法值回落 4）。"""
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
    """把已无任何命中的流 ``has_hit`` 回落 False（``NOT EXISTS`` 单条 UPDATE，无竞态窗口）。"""
    keys = list(dict.fromkeys(str(key) for key in flow_keys if key))
    has_hit_elsewhere = AccessFlowHit.objects.filter(flow_key_id=OuterRef("key_hash"))
    for start in range(0, len(keys), _DELETE_BATCH):
        chunk = keys[start : start + _DELETE_BATCH]
        AccessFlow.objects.filter(has_hit=True, key_hash__in=chunk).exclude(Exists(has_hit_elsewhere)).update(has_hit=False)


def _hits_fingerprint(policy_ids: list[int]) -> tuple[int, int]:
    """按 policy_id 集合取旧命中的 ``(行数, CRC32 和)``，MySQL 专用；非 MySQL 返回 ``(-1, 0)``。

    与 Python 侧对展开结果的同口径计算比对：行数 + CRC32 和一致则跳过 12 万行回传与内存 diff。
    """
    if connection.vendor != "mysql":
        return (-1, 0)
    placeholders = ",".join(["%s"] * len(policy_ids))
    table = AccessFlowHit._meta.db_table
    sql = f"SELECT COUNT(*), COALESCE(SUM(CRC32(CONCAT(flow_key, ':', policy_id))), 0) FROM {table} WHERE policy_id IN ({placeholders})"
    with connection.cursor() as cursor:
        cursor.execute(sql, policy_ids)
        count, checksum = cursor.fetchone()
    return int(count), int(checksum) % (1 << 32)


def _write_group(
    rows_by_pk: dict[int, AccessFlowPolicy],
    targets: dict[int, str],
    contexts: dict[int, dict],
    group: dict[ComboKey, list[int]],
    policy_pks: list[int],
    *,
    check_current: bool,
) -> tuple[int, int, int, int, int, int, int, int]:
    """一组策略一个事务：旧命中与新展开一致则跳过读旧/删插，否则内存 diff 只写差异，最后切签名。

    MySQL 下先比「旧命中集合指纹」（行数 + CRC32 和）：一致时不必回传 12 万旧行（pymysql 逐行解析
    是秒级开销），直接跳过读旧与 diff；不一致/非 MySQL 才读旧命中做内存 diff。旧命中集合为空
    （新设备）时差集即全量插入。has_hit 刷新在事务提交后只针对确实变化的流。目标签名已过期的
    策略不写也不切换，计入 ``stale``。返回
    ``(新建流, 命中写入数, 删除命中数, 过期策略数, 读旧ms, 删除ms, 查流ms, 写命中ms)``。
    """
    stale = 0
    if check_current:
        latest = current_policy_signatures(rows_by_pk[policy_pks[0]].device_id)
        valid_pks = [pk for pk in policy_pks if latest.get(pk, targets[pk]) == targets[pk]]
        stale = len(policy_pks) - len(valid_pks)
        if stale:
            valid_set = set(valid_pks)
            group = {key: [pk for pk in pks if pk in valid_set] for key, pks in group.items()}
            group = {key: pks for key, pks in group.items() if pks}
    else:
        valid_pks = list(policy_pks)
    if not valid_pks or not group:
        return (0, 0, 0, stale, 0, 0, 0, 0)
    policy_rows = [rows_by_pk[pk] for pk in valid_pks]
    policy_ids = [row.pk for row in policy_rows]
    id_to_pk = {row.pk: row.policy_pk for row in policy_rows}
    old_signatures = {row.pk: row.signature for row in policy_rows}
    old_contexts = {row.pk: row.context for row in policy_rows}
    key_map = {key: flow_key_hash(key) for key in group}
    new_crc = 0
    new_count = 0
    for key, pks in group.items():
        digest = key_map[key]
        for policy_pk in pks:
            new_count += 1
            new_crc = (new_crc + zlib.crc32(f"{digest}:{rows_by_pk[policy_pk].pk}".encode("ascii"))) & 0xFFFFFFFF
    read_ms = delete_ms = ensure_ms = insert_ms = 0.0
    old_map: dict[tuple[int, str], int] = {}
    to_delete_ids: list[int] = []
    insert_items: list[tuple[str, int]] = []
    created = 0
    with transaction.atomic():
        read_started = time.perf_counter()
        old_count, old_crc = _hits_fingerprint(policy_ids)
        same = old_count == new_count and old_crc == new_crc
        if not same:
            for hit_id, flow_key_id, policy_id in (
                AccessFlowHit.objects.filter(policy_id__in=policy_ids).order_by().values_list("id", "flow_key_id", "policy_id").iterator(chunk_size=5000)
            ):
                old_map[(id_to_pk.get(policy_id, policy_id), flow_key_id)] = hit_id
        read_ms = (time.perf_counter() - read_started) * 1000
        if not same:
            new_pairs = {(policy_pk, key_map[key]) for key, pks in group.items() for policy_pk in pks}
            to_delete_ids = [hit_id for pair, hit_id in old_map.items() if pair not in new_pairs]
            insert_items = sorted(
                ((key_map[key], policy_pk) for key, pks in group.items() for policy_pk in pks if (policy_pk, key_map[key]) not in old_map),
            )
            ensure_started = time.perf_counter()
            insert_keys = {key for key, pks in group.items() if any((policy_pk, key_map[key]) not in old_map for policy_pk in pks)}
            if insert_keys:
                _insert_key_map, created = _ensure_flow_keys(insert_keys)
            ensure_ms = (time.perf_counter() - ensure_started) * 1000
            delete_started = time.perf_counter()
            for start in range(0, len(to_delete_ids), _DELETE_BATCH):
                AccessFlowHit.objects.filter(id__in=to_delete_ids[start : start + _DELETE_BATCH]).delete()
            delete_ms = (time.perf_counter() - delete_started) * 1000
            insert_started = time.perf_counter()
            if insert_items:
                hit_rows = [AccessFlowHit(flow_key_id=flow_key_id, policy_id=rows_by_pk[policy_pk].pk) for flow_key_id, policy_pk in insert_items]
                AccessFlowHit.objects.bulk_create(hit_rows, batch_size=_HIT_WRITE_BATCH, ignore_conflicts=True)
            insert_ms = (time.perf_counter() - insert_started) * 1000
        for row in policy_rows:
            row.signature = targets[row.policy_pk]
            row.context = contexts[row.policy_pk]
        changed_rows = [row for row in policy_rows if row.signature != old_signatures[row.pk] or row.context != old_contexts[row.pk]]
        if changed_rows:
            AccessFlowPolicy.objects.bulk_update(changed_rows, ["signature", "context"], batch_size=_POLICY_UPDATE_BATCH)
    # has_hit 只在变化的流上刷新，且放事务外：事务内不持有 AccessFlow 行 X 锁
    if insert_items:
        _mark_has_hit_true({flow_key_id for flow_key_id, _policy_pk in insert_items})
    if to_delete_ids:
        new_key_set = set(key_map.values())
        orphans = {flow_key_id for (_pk, flow_key_id) in old_map if flow_key_id not in new_key_set}
        if orphans:
            _refresh_has_hit(orphans)
    return (created, len(insert_items), len(to_delete_ids), stale, round(read_ms), round(delete_ms), round(ensure_ms), round(insert_ms))


def _write_group_inline(rows_by_pk, targets, contexts, group, policy_pks, check_current: bool) -> tuple:
    return _with_db_retry(lambda: _write_group(rows_by_pk, targets, contexts, group, policy_pks, check_current=check_current))


def _configure_write_session() -> None:
    """线程独占连接上的会话设置：READ COMMITTED 消间隙锁、关外键检查消父行 S 锁。"""
    with connection.cursor() as cursor:
        cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
        if connection.vendor == "mysql":
            cursor.execute("SET SESSION foreign_key_checks = 0")


def _write_group_threaded(rows_by_pk, targets, contexts, group, policy_pks, check_current: bool) -> tuple:
    try:
        _configure_write_session()
        return _with_db_retry(lambda: _write_group(rows_by_pk, targets, contexts, group, policy_pks, check_current=check_current))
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
) -> PoliciesApplyResult:
    """把一批策略按组写入访问流：每组一个事务「读旧命中 → 内存 diff → 只写差异 → 切签名」。

    展开前先按估计流数把大策略排前（删除耗时与策略的旧命中数成正比，大组先开工避免小组
    排队等它），再按策略顺序累加，凑满 ``ACCESS_FLOW_SHARD_SIZE`` 个流键切一组（组边界只在
    策略之间，一条策略的命中不跨组，超大策略单独成组），组内按 ``key_hash`` 排序写；
    各组立即提交线程池并发（数组按 ``ACCESS_FLOW_WRITE_THREADS``；调用方已在事务内或
    线程数 ≤ 1 时顺序写）。某组失败只影响该组：其签名未切换，
    下次重建的 diff 仍会命中它，重放幂等。
    """
    policy_list = sorted(policies, key=_policy_flow_estimate, reverse=True)
    if not policy_list:
        return PoliciesApplyResult()
    device_id = device.pk
    target_map = {int(pk): str(sig or "") for pk, sig in targets.items()}
    context_map = {policy.pk: _context_of(policy) for policy in policy_list}
    batch = batch_size or _write_batch_size()
    worker_threads = _write_threads() if threads is None else threads
    if connection.in_atomic_block:
        # 调用方已持有事务时工作线程看不到未提交数据/会等锁，强制顺序写
        worker_threads = 1
    started = time.perf_counter()
    logger.info(
        "[访问流计时] 分组写库开始 设备=%s 策略=%d 组大小=%d 线程=%d",
        device.hostname,
        len(policy_list),
        batch,
        worker_threads,
    )

    rows_by_pk = _ensure_policy_rows(device_id, [policy.pk for policy in policy_list])
    total_flows = 0
    created_flows = 0
    total_hits = 0
    deleted_hits = 0
    switched = 0
    stale_count = 0
    pool = None
    in_flight: dict = {}
    group_no = 0

    def drain_one() -> None:
        nonlocal created_flows, total_hits, deleted_hits, switched, stale_count
        future = next(as_completed(in_flight))
        meta = in_flight.pop(future)
        try:
            created, hits, deleted, stale, read_ms, delete_ms, ensure_ms, insert_ms = future.result()
        except Exception as exc:
            logger.error(
                "[访问流计时] 分组 #%d 失败 设备=%s 键=%d 策略=%d 耗时=%dms 错误=%s",
                meta["number"],
                device.hostname,
                meta["keys"],
                len(meta["pks"]),
                round((time.perf_counter() - meta["started"]) * 1000),
                exc,
            )
            raise
        created_flows += created
        total_hits += hits
        deleted_hits += deleted
        switched += len(meta["pks"]) - stale
        stale_count += stale
        total_ms = round((time.perf_counter() - meta["started"]) * 1000)
        write_ms = read_ms + delete_ms + ensure_ms + insert_ms
        logger.info(
            "[访问流计时] 分组 #%d 完成 设备=%s 键=%d 策略=%d 新建流=%d 命中=%d 删旧命中=%d 过期=%d 读旧=%dms 删=%dms 查流=%dms 写命中=%dms 排队=%dms 写总=%dms 累计=%dms",
            meta["number"],
            device.hostname,
            meta["keys"],
            len(meta["pks"]),
            created,
            hits,
            deleted,
            stale,
            read_ms,
            delete_ms,
            ensure_ms,
            insert_ms,
            max(0, total_ms - write_ms),
            write_ms,
            round((time.perf_counter() - started) * 1000),
        )

    def drain_all() -> None:
        while in_flight:
            drain_one()

    def flush(current_group: dict[ComboKey, list[int]], current_pks: list[int]) -> None:
        nonlocal pool, group_no, created_flows, total_hits, deleted_hits, switched, stale_count
        if not current_group:
            return
        group_no += 1
        keys = len(current_group)
        group_started = time.perf_counter()
        logger.info(
            "[访问流计时] 分组 #%d 开始 设备=%s 键=%d 策略=%d 累计流=%d 累计=%dms",
            group_no,
            device.hostname,
            keys,
            len(current_pks),
            total_flows,
            round((group_started - started) * 1000),
        )
        args = (rows_by_pk, target_map, context_map, current_group, current_pks, check_current)
        if worker_threads <= 1:
            created, hits, deleted, stale, read_ms, delete_ms, ensure_ms, insert_ms = _write_group_inline(*args)
            created_flows += created
            total_hits += hits
            deleted_hits += deleted
            switched += len(current_pks) - stale
            stale_count += stale
            write_ms = read_ms + delete_ms + ensure_ms + insert_ms
            logger.info(
                "[访问流计时] 分组 #%d 完成 设备=%s 键=%d 策略=%d 新建流=%d 命中=%d 删旧命中=%d 过期=%d 读旧=%dms 删=%dms 查流=%dms 写命中=%dms 排队=0ms 写总=%dms 累计=%dms",
                group_no,
                device.hostname,
                keys,
                len(current_pks),
                created,
                hits,
                deleted,
                stale,
                read_ms,
                delete_ms,
                ensure_ms,
                insert_ms,
                write_ms,
                round((time.perf_counter() - started) * 1000),
            )
            return
        if pool is None:
            pool = ThreadPoolExecutor(max_workers=worker_threads, thread_name_prefix="af-group")
        in_flight[pool.submit(_write_group_threaded, *args)] = {
            "number": group_no,
            "keys": keys,
            "pks": list(current_pks),
            "started": group_started,
        }
        if len(in_flight) >= worker_threads * 2:
            drain_one()

    successful = False
    try:
        current_group: dict[ComboKey, list[int]] = {}
        current_pks: list[int] = []
        for policy in policy_list:
            policy_pk = policy.pk
            for flow in iter_policy_flows(policy):
                key: ComboKey = flow["key"]
                total_flows += 1
                bucket_pks = current_group.get(key)
                if bucket_pks is None:
                    current_group[key] = [policy_pk]
                elif policy_pk not in bucket_pks:
                    bucket_pks.append(policy_pk)
            current_pks.append(policy_pk)
            if len(current_group) >= batch:
                flush(current_group, current_pks)
                current_group = {}
                current_pks = []
        flush(current_group, current_pks)
        drain_all()
        successful = True
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=not successful)

    logger.info(
        "[访问流计时] 设备=%s 分组写库 策略=%d 流=%d 新建流=%d 命中=%d 切换=%d 过期=%d 删旧命中=%d 分组=%d 耗时=%dms",
        device.hostname,
        len(policy_list),
        total_flows,
        created_flows,
        total_hits,
        switched,
        stale_count,
        deleted_hits,
        group_no,
        round((time.perf_counter() - started) * 1000),
    )
    return PoliciesApplyResult(
        flows=total_flows,
        created_flows=created_flows,
        hits=total_hits,
        switched=switched,
        stale=stale_count,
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
    """兼容单策略入口：内部走分组写库（线程数固定 1，顺序写）。"""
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
    seen: set[tuple[str, int]] = set()
    for key, bucket in merged.items():
        digest = key_map[key]
        for context_key, context in bucket["contexts"].items():
            device_id, policy_pk = _hit_identity(context_key, context)
            policy_id, _signature = policy_map[(device_id, policy_pk)]
            identity = (digest, policy_id)
            if identity in seen:
                continue
            seen.add(identity)
            hit_rows.append(AccessFlowHit(flow_key_id=digest, policy_id=policy_id))
    if hit_rows:
        AccessFlowHit.objects.bulk_create(hit_rows, batch_size=_HIT_WRITE_BATCH, ignore_conflicts=True)
        _mark_has_hit_true(key_map.values())
    return (created_flows, 0)


def rebuild_device(device, *, threads: int | None = None) -> tuple[int, int]:
    """一台设备的完整重建（同步、进程内，``--sync`` / 测试入口）。

    按当前内容签名全量重写（每组先删旧命中再写，忽略 ConfigSignature），并删除已不存在的
    策略快照；流表不清理，返回 ``(新建流数, 0)``。``threads=None`` 时用运行级配置。
    """
    started = time.perf_counter()
    policies = list(_device_policies(device))
    hashes = {policy.pk: policy_hash(policy) for policy in policies}
    result = apply_policies(device, policies, hashes, check_current=False, threads=threads)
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
