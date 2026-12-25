"""策略展开：把 Policy 的 src/dst/service 三个 M2M 展开成访问流（AccessFlow）并合并入库。

三个维度是笛卡尔积（≈343 行/策略），同一条访问流又可能出现在多台设备/多条策略上——
所以唯一键是归一化后的**十一元组**（地址三段 ×2 + protocol/port/port2/service_name + action），
策略上下文快照拆在 ``AccessFlowPolicy``（每策略一份），命中关系拆在 ``AccessFlowHit``（``flow + policy``）。

写库是**先查后合并 + bulk**，**只给单写者用**（只有 access_flow_consumer 写 AccessFlow），
所以不需要 ON CONFLICT / 行锁。键语义、归一规则与同步语义见 handbook/analysis.md
"""

from __future__ import annotations

import ipaddress
import time
from itertools import product
from logging import getLogger
from typing import Any, Iterable

from django.db import transaction
from django.db.models import Prefetch

from analysis.models import AccessFlow, AccessFlowHit, AccessFlowPolicy, flow_key_hash

logger = getLogger(__name__)

#: 协议维度的「任意」哨兵（protocol 字段的合法取值之一）
ANY = "any"

#: 地址维度的「任意」哨兵三段：0.0.0.0/0。与显式的 0.0.0.0/0 子网同键——语义本就
#: 相同，聚到一行是期望行为（见 AccessFlow 的 docstring）
ANY_ADDR: tuple[str, int, str] = ("0.0.0.0", 0, "")

#: 按 key 分块查已存在行时的块大小：OR 出上千个键会把 SQL 撑爆
_CHUNK = 500
#: 命中关系一次 bulk 写入/更新的批量
_HIT_BATCH = 500
#: 流关系一次 INSERT 的批量（行数多、单行小，放大到 2000 少几轮写入）
_HIT_WRITE_BATCH = 2000
#: 关系写入前按 flow_key 排序分组的流数上限（整片 6500 行一次排序，太大时分段控内存）
_HIT_GROUP = 5000
#: 空流清理的 id 批量（比 _CHUNK 大：孤儿判定走 pk + 命中表索引，批量大些少几轮）
_PRUNE_CHUNK = 2000
#: key_hash 单列 IN 查询的批量（比 _CHUNK 大：单列 IN 2000 个参数约 70KB，少几轮往返）
_KEY_LOOKUP_CHUNK = 2000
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

#: 归一化后的地址三段：(ip, 前缀长度, 范围结束地址)
AddrPart = tuple[str, int, str]
#: 唯一键十一元组：(源ip, 源前缀, 源范围尾, 目的ip, 目的前缀, 目的范围尾,
#: 协议, 起始端口, 结束端口, 占位服务名, 动作)——占位服务名是「解析依据为服务名」
#: 的内置/无定义段服务的键位（protocol 固定 any、端口两段空），非占位流恒为空串
ComboKey = tuple[str, int, str, str, int, str, str, str, str, str, str]


def _canon_ip(value: Any) -> str | None:
    """IP 规范化：IPv6 大小写/压缩写法必须落到同一个键。委托给 ``netops.utils.ip``。"""
    from netops.utils.ip import canon_ip_or_none

    return canon_ip_or_none(value)


def _host_part(ip: str) -> AddrPart:
    """单 IP → 三段（前缀长度按地址族取满：v4=32、v6=128）。"""
    return (ip, 32 if ipaddress.ip_address(ip).version == 4 else 128, "")


def _addr_parts(book) -> list[AddrPart]:
    """一条 AddressBook 记录 → 归一化后的地址三段列表（组会展开成多个成员）。"""
    kind = book.address_type
    if kind == "host":
        ip = _canon_ip(book.ip_address)
        return [_host_part(ip)] if ip else [ANY_ADDR]
    if kind == "subnet":
        if book.ip_address and book.ip_netmask is not None:
            try:
                network = ipaddress.ip_network(f"{book.ip_address}/{book.ip_netmask}", strict=False)
                return [(str(network.network_address), network.prefixlen, "")]
            except ValueError:
                pass
        ip = _canon_ip(book.ip_address)
        return [_host_part(ip)] if ip else [ANY_ADDR]
    if kind == "range":
        start, end = _canon_ip(book.ip_start), _canon_ip(book.ip_end)
        # range 没有前缀语义，prefix 固定 0；区分度靠 range_end 非空
        return [(start, 0, end)] if start and end else [ANY_ADDR]
    if kind == "addressbook":
        # 组展开成成员；空组（占位记录或解析还没填内容）按 any——宁可标「任意」也不丢策略
        parts: list[AddrPart] = []
        seen: set[AddrPart] = set()
        for child in book.children.all():
            for part in _addr_parts(child):
                if part not in seen:
                    seen.add(part)
                    parts.append(part)
        return parts or [ANY_ADDR]
    return [ANY_ADDR]


def _dim_parts(books: Iterable) -> list[AddrPart]:
    """一个地址维度（M2M 查询集）→ 去重后的三段列表；空维度回退 ``[ANY_ADDR]``。"""
    parts: list[AddrPart] = []
    seen: set[AddrPart] = set()
    for book in books:
        for part in _addr_parts(book):
            if part not in seen:
                seen.add(part)
                parts.append(part)
    return parts or [ANY_ADDR]


def service_parts(service) -> tuple[str, str, str, str]:
    """一条 Service → ``(protocol, port, port2, service_name)``。

    protocol 取值与 ``Service.protocol`` 同一套（空值归 any）；port2 表示范围结束，
    与 port 相同或为空时归一成空串（``80-80`` 就是单端口）；icmp 等无端口的服务
    两段皆空。端口归一委托 ``netops.utils.ports.normalize_port``。

    占位记录（内置服务 / 服务组等没有定义段的引用）以**服务名**作为解析依据：
    返回 ``(any, "", "", 名字)``——名字进键，不与真正的 any 流混键、审计口径
    不被放大；协议字段恒 any 是「解析不出协议端口」的忠实表达。
    """
    from netops.utils.ports import normalize_port

    if service.placeholder:
        return (ANY, "", "", str(service.name).strip().lower())

    protocol = str(service.protocol or "").strip().lower() or ANY
    if protocol == "icmp":
        # ICMP 无端口语义：存量行可能带着模板误抓的 type 值（icmp/8），出口处统一归空，
        # 保证这条流与其它设备真正的 icmp 行同键聚合
        return (protocol, "", "", "")
    port, port2 = normalize_port(service.port, service.port2)
    return (protocol, port, port2, "")


def _context_of(policy) -> dict[str, Any]:
    """一条策略 → 它在这行 contexts 里的载荷（设备信息冗余进来，查询时免 join）。"""
    return {
        "device_id": policy.device_id,
        "hostname": policy.device.hostname,
        "policy_pk": policy.pk,
        # Policy.policy_id 是设备内的策略编号（与 pk 不是一回事），两个都留
        "policy_id": policy.policy_id,
        "name": policy.name,
        "action": policy.action,
        "order": policy.order,
        "enabled": policy.enabled,
    }


def _device_policies(device):
    """一台设备的策略查询集（prefetch 地址组与端口定义，按 order 排序）。"""
    from configs.models import AddressBook, Policy

    return (
        Policy.objects.filter(device=device)
        .select_related("device")
        .prefetch_related(
            # 组成员要随组一起取，否则 _addr_parts 里逐本书查 children 是 N+1
            Prefetch("source_addresses", queryset=AddressBook.objects.prefetch_related("children")),
            Prefetch("destination_addresses", queryset=AddressBook.objects.prefetch_related("children")),
            "services",
        )
        .order_by("order")
    )


def iter_policy_flows(policy):
    """一条策略 → 流式笛卡尔积；逐条产出 ``{"key", "contexts"}``，不整批物化。"""
    sources = _dim_parts(policy.source_addresses.all())
    destinations = _dim_parts(policy.destination_addresses.all())
    services = list(dict.fromkeys(service_parts(s) for s in policy.services.all())) or [(ANY, "", "", "")]

    context_key = f"{policy.device_id}:{policy.pk}"
    context = _context_of(policy)
    # action 归一进键：模型 choices 管不到「没走序列化器的手工数据」，与端口归一
    # 同哲学——出口处兜一次底，键值恒为小写 allow/deny
    action = str(policy.action or "allow").strip().lower() or "allow"
    if action not in ("allow", "deny"):
        action = "allow"
    for source, destination, service in product(sources, destinations, services):
        yield {"key": (*source, *destination, *service, action), "contexts": {context_key: context}}


def expand_policy(policy) -> list[dict]:
    """一条策略 → 笛卡尔积展开结果列表（测试 / 小规模调用；流式投递用 iter_policy_flows）。"""
    return list(iter_policy_flows(policy))


def iter_device_flows(device):
    """一台设备 → 逐策略流式展开的流条目（不整机合并，投递侧按片消费）。"""
    for policy in _device_policies(device):
        yield from iter_policy_flows(policy)


def collect_device_flows(device) -> list[dict]:
    """一台设备的全部策略 → 按唯一键聚合后的展开结果（--sync / 重建用）。"""
    # 计时口径：查询 = 主表 + prefetch 取数，展开 = 笛卡尔积 + 聚合（纯 CPU）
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


def _row_key(row: AccessFlow) -> ComboKey:
    return (
        row.src_ip,
        row.src_prefix,
        row.src_range_end,
        row.dst_ip,
        row.dst_prefix,
        row.dst_range_end,
        row.protocol,
        row.port,
        row.port2,
        row.service_name,
        row.action,
    )


def _existing_flow_hashes(flow_hashes: Iterable[str]) -> set[str]:
    """按 ``key_hash`` 批量查已存在的流行（单列 IN，只取一列，不回查自增 id）。"""
    existing: set[str] = set()
    hashes = list(dict.fromkeys(flow_hashes))
    for start in range(0, len(hashes), _KEY_LOOKUP_CHUNK):
        chunk = hashes[start : start + _KEY_LOOKUP_CHUNK]
        existing.update(AccessFlow.objects.filter(key_hash__in=chunk).values_list("key_hash", flat=True))
    return existing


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


def _ensure_flows(merged: dict[ComboKey, dict]) -> tuple[dict[ComboKey, str], set[ComboKey]]:
    """确保本批流键都有 AccessFlow 行，返回 ``(key→key_hash 映射, 新建键集合)``。

    流身份由规范键预先算出（``key_hash``），插入后**不需要回查自增 id**：命中关系直接用
    hash 写。一次单列 ``key_hash IN`` 查询只用于统计 ``created`` 与保留重放幂等；
    插入用 ``ignore_conflicts`` 兜底并发/重投。
    """
    keys = list(merged)
    flow_keys = {key: flow_key_hash(key) for key in keys}
    existing = _existing_flow_hashes(flow_keys.values())
    created_keys = {key for key in keys if flow_keys[key] not in existing}
    missing = list(created_keys)
    for start in range(0, len(missing), _CHUNK):
        chunk = missing[start : start + _CHUNK]
        AccessFlow.objects.bulk_create([_flow_from_key(key) for key in chunk], batch_size=_CHUNK, ignore_conflicts=True)
    return flow_keys, created_keys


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


def _desired_policy_contexts(merged: dict[ComboKey, dict]) -> dict[tuple[int, int], dict]:
    """本批涉及的 ``(device_id, policy_pk) → 策略上下文快照``。"""
    desired: dict[tuple[int, int], dict] = {}
    for bucket in merged.values():
        for context_key, context in bucket["contexts"].items():
            desired[_hit_identity(context_key, context)] = context
    return desired


def _fetch_policy_map(pairs: Iterable[tuple[int, int]]) -> dict[tuple[int, int], tuple[int, dict]]:
    """按 ``(device_id, policy_pk)`` 查策略快照映射；只查给定的身份，不整设备全量。"""
    grouped: dict[int, list[int]] = {}
    for device_id, policy_pk in pairs:
        grouped.setdefault(device_id, []).append(policy_pk)
    mapping: dict[tuple[int, int], tuple[int, dict]] = {}
    for device_id, policy_pks in grouped.items():
        rows = AccessFlowPolicy.objects.filter(device_id=device_id, policy_pk__in=policy_pks).values_list("id", "device_id", "policy_pk", "context")
        for row in rows:
            mapping[(int(row[1]), int(row[2]))] = (int(row[0]), row[3])
    return mapping


def _ensure_policies(merged: dict[ComboKey, dict]) -> dict[tuple[int, int], int]:
    """确保本批策略上下文快照存在且内容最新，返回 ``(device_id, policy_pk) → 快照 id`` 映射。"""
    desired = _desired_policy_contexts(merged)
    if not desired:
        return {}
    existing = _fetch_policy_map(desired)
    to_create: list[AccessFlowPolicy] = []
    to_update: list[AccessFlowPolicy] = []
    for (device_id, policy_pk), context in desired.items():
        found = existing.get((device_id, policy_pk))
        if found is None:
            to_create.append(AccessFlowPolicy(device_id=device_id, policy_pk=policy_pk, context=context))
            continue
        policy_row_id, old_context = found
        if old_context != context:
            to_update.append(AccessFlowPolicy(pk=policy_row_id, context=context))
    if to_create:
        AccessFlowPolicy.objects.bulk_create(to_create, batch_size=_HIT_BATCH)
        # 只回查新建的身份（MySQL 的 bulk_create 不回填主键）
        existing.update(_fetch_policy_map((row.device_id, row.policy_pk) for row in to_create))
    if to_update:
        AccessFlowPolicy.objects.bulk_update(to_update, ["context"], batch_size=_HIT_BATCH)
    return {pair: value[0] for pair, value in existing.items() if pair in desired}


def _upsert_hits(flow_keys: dict[ComboKey, str], policy_map: dict[tuple[int, int], int], merged: dict[ComboKey, dict]) -> int:
    """批量写入 M2M 关系（``ignore_conflicts``，唯一约束兜底重复），返回本批尝试写入的行数。

    flow 身份是 ``key_hash``，policy 仍是快照代理 id；同一 ``(flow_key, policy)`` 跨片
    不会重复（片内按流键聚合），重放/重投由唯一约束忽略。因为不查已有关系，无法精确
    统计「变更流数」（``updated`` 恒 0）。整片按 ``flow_key`` 排序后分组写入（2000 行/
    批），减少往返并缓解随机 hash 在 ``(flow_key, policy)`` 唯一索引上的页分裂。
    """
    ordered = sorted(merged, key=lambda item: flow_keys[item])
    written = 0
    for start in range(0, len(ordered), _HIT_GROUP):
        group = ordered[start : start + _HIT_GROUP]
        desired: dict[tuple[str, int], AccessFlowHit] = {}
        for key in group:
            flow_key = flow_keys[key]
            for context_key, context in merged[key]["contexts"].items():
                device_id, policy_pk = _hit_identity(context_key, context)
                policy_row_id = policy_map[(device_id, policy_pk)]
                desired[(flow_key, policy_row_id)] = AccessFlowHit(flow_key_id=flow_key, policy_id=policy_row_id)
        if desired:
            rows = sorted(desired.values(), key=lambda row: (row.flow_key_id, row.policy_id))
            AccessFlowHit.objects.bulk_create(rows, batch_size=_HIT_WRITE_BATCH, ignore_conflicts=True)
            written += len(rows)
    return written


def _upsert_merged(merged: dict[ComboKey, dict]) -> tuple[int, int, dict[ComboKey, str], dict[tuple[int, int], int]]:
    """合并写入流行、策略上下文与关系，返回 ``(新建流数, 0, 流键映射, 策略映射)``。

    流以 ``key_hash`` 为身份：不先查/回查自增 id；关系直接 ``ignore_conflicts`` 批量写、
    不再先查已有关系，``updated`` 恒为 0（日志字段保留但不再精确）。不再刷新 ``updated_at``。
    """
    started = time.perf_counter()
    flow_keys, created_keys = _ensure_flows(merged)
    flows_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    policy_map = _ensure_policies(merged)
    policies_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    hit_rows = _upsert_hits(flow_keys, policy_map, merged)
    hits_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "[访问流计时] 写库细分 键=%d 关系行=%d 流=%dms 策略=%dms 关系=%dms",
        len(merged),
        hit_rows,
        round(flows_ms),
        round(policies_ms),
        round(hits_ms),
    )
    return len(created_keys), 0, flow_keys, policy_map


def upsert_flows(flows: Iterable[dict]) -> tuple[int, int]:
    """批量合并入库，返回 ``(新建流数, 变更流数)``。

    同批按流键聚合 → 分块确保流行存在 → 按 (device, policy) 维护策略快照 →
    按 (flow, policy) 合并 M2M 关系；无实际变化的重放不产生写入。
    """
    merged = _merge_flows(flows)
    if not merged:
        return (0, 0)
    started = time.perf_counter()
    with transaction.atomic():
        created, updated, _flow_ids, _policy_map = _upsert_merged(merged)
    logger.info(
        "[访问流计时] upsert 键=%d 新建=%d 更新=%d 耗时=%dms",
        len(merged),
        created,
        updated,
        round((time.perf_counter() - started) * 1000),
    )
    return (created, updated)


def prune_empty_flows(flow_keys: Iterable[str]) -> int:
    """删掉已无命中关系的流行（按 ``key_hash``），返回删除行数。

    孤儿判定用 ``hits__isnull``（LEFT JOIN 后判空）代替 ``Count`` 聚合：批量放大到
    2000 个 hash，只走 key_hash 唯一索引与命中表索引，也不再为 survivors 二次查询。
    不再刷新存活流的 ``updated_at``。
    """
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


def _drop_device_state(device_id: int) -> tuple[int, list[str]]:
    """删掉一台设备的全部命中关系与策略快照，返回 ``(删除命中数, 候选流 key_hash)``（不清理空流）。"""
    started = time.perf_counter()
    candidate_ids = list(AccessFlowHit.objects.filter(policy__device_id=device_id).values_list("flow_key_id", flat=True).distinct())
    collected_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    deleted_hits, _ = AccessFlowHit.objects.filter(policy__device_id=device_id).delete()
    deleted_hits_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    AccessFlowPolicy.objects.filter(device_id=device_id).delete()
    deleted_policies_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "[访问流计时] 重置清理 设备=%d 候选流=%d 删命中=%d 收集=%dms 删关系=%dms 删策略=%dms",
        device_id,
        len(candidate_ids),
        deleted_hits,
        round(collected_ms),
        round(deleted_hits_ms),
        round(deleted_policies_ms),
    )
    return deleted_hits, candidate_ids


def _remove_device_state(device_id: int) -> tuple[int, int]:
    """删掉一台设备的全部命中关系与策略快照并清理空流行，返回 ``(删除命中数, 删除流数)``。"""
    deleted_hits, candidate_ids = _drop_device_state(device_id)
    deleted_flows = prune_empty_flows(candidate_ids)
    return deleted_hits, deleted_flows


def remove_device_context(device_id: int) -> int:
    """删掉一台设备的全部命中关系与策略快照，返回受影响行数（空流行一并删除）。"""
    started = time.perf_counter()
    with transaction.atomic():
        deleted_hits, deleted_flows = _remove_device_state(device_id)
    logger.info(
        "[访问流计时] 摘残留 设备=%d 删除命中=%d 删除流=%d 耗时=%dms",
        device_id,
        deleted_hits,
        deleted_flows,
        round((time.perf_counter() - started) * 1000),
    )
    return deleted_hits + deleted_flows


def reset_device(device_id: int, flows: list[dict]) -> tuple[int, int, list[str]]:
    """多片批次首片：同一事务里清掉该设备旧关系与策略快照并写入本片，返回 ``(新建, 更新, 候选流 key_hash)``。

    旧流**不在这里删**：候选 hash 交给末片 ``prune_empty_flows`` 清理本轮仍未命中的那部分，
    本轮还会命中的旧流直接复用（避免「删了又建」与 pk 抖动）。后续片只增量 ``upsert_flows``。
    """
    merged = _merge_flows(flows)
    started = time.perf_counter()
    with transaction.atomic():
        _deleted_hits, candidate_ids = _drop_device_state(device_id)
        created, updated, _flow_ids, _policy_map = _upsert_merged(merged)
    logger.info(
        "[访问流计时] reset 设备=%d 键=%d 新建=%d 更新=%d 候选流=%d 耗时=%dms",
        device_id,
        len(merged),
        created,
        updated,
        len(candidate_ids),
        round((time.perf_counter() - started) * 1000),
    )
    return (created, updated, candidate_ids)


def _delete_stale_device_hits(
    device_id: int,
    desired_hits: set[tuple[str, int]],
    desired_policy_ids: set[int],
) -> None:
    """删掉该设备不再命中的关系与无用策略快照（分批，内存不随命中数增长）。"""
    stale_flow_keys: set[str] = set()
    obsolete_ids = list(AccessFlowPolicy.objects.filter(device_id=device_id).exclude(pk__in=desired_policy_ids).values_list("pk", flat=True))
    if obsolete_ids:
        stale_flow_keys.update(AccessFlowHit.objects.filter(policy_id__in=obsolete_ids).values_list("flow_key_id", flat=True).distinct())
        AccessFlowHit.objects.filter(policy_id__in=obsolete_ids).delete()
        AccessFlowPolicy.objects.filter(pk__in=obsolete_ids).delete()

    last_pk = 0
    while True:
        rows = list(AccessFlowHit.objects.filter(policy__device_id=device_id, pk__gt=last_pk).order_by("pk").values_list("pk", "flow_key_id", "policy_id")[:2000])
        if not rows:
            break
        last_pk = int(rows[-1][0])
        stale: list[int] = []
        for pk, flow_key, policy_id in rows:
            if (flow_key, int(policy_id)) not in desired_hits:
                stale.append(int(pk))
                stale_flow_keys.add(flow_key)
        if stale:
            AccessFlowHit.objects.filter(pk__in=stale).delete()
    if stale_flow_keys:
        prune_empty_flows(stale_flow_keys)


def sync_device(device_id: int, flows: list[dict]) -> tuple[int, int]:
    """把一台设备的访问流状态**同步**成 ``flows``：先合并写入，再摘除残留命中。

    与「先删后建」的区别：重放同一批数据时两步都是空操作（真幂等，行 pk 不抖动，
    created 不虚高）；策略改了则是新键并入、旧键残留被摘掉。整段一个事务——中途
    失败不会留下「合了一半」的残局。设备没有策略时等价于清理。
    """
    merged = _merge_flows(flows)
    with transaction.atomic():
        created, updated, flow_keys, policy_map = _upsert_merged(merged)
        desired_hits: set[tuple[str, int]] = set()
        desired_policy_ids: set[int] = set()
        for key, bucket in merged.items():
            flow_key = flow_keys[key]
            for context_key, context in bucket["contexts"].items():
                context_device_id, policy_pk = _hit_identity(context_key, context)
                if context_device_id != device_id:
                    continue
                policy_row_id = policy_map[(context_device_id, policy_pk)]
                desired_hits.add((flow_key, policy_row_id))
                desired_policy_ids.add(policy_row_id)
        _delete_stale_device_hits(device_id, desired_hits, desired_policy_ids)
    return (created, updated)


def rebuild_device(device) -> tuple[int, int]:
    """一台设备的完整重建（同步、进程内，--sync 入口）：流式展开 + 分片写库。

    单片走整机差量 ``sync_device``（重放零写入）；达到分片阈值后首片 ``reset_device``
    清旧关系/策略并写入、后续片 ``upsert_flows`` 增量合并，末片再清理未再命中的旧流。设备没有策略时等价于清理。
    """
    from analysis.access_stream import decode_batch, encode_chunks

    chunks = iter(encode_chunks(device, iter_device_flows(device)))
    first = next(chunks, None)
    if first is None:
        return sync_device(device.pk, [])
    first_fields, rows = first
    first_flows = decode_batch(first_fields).flows
    second = next(chunks, None)
    if second is None:
        created, updated = sync_device(device.pk, first_flows)
        logger.info("设备 %s AccessFlow 重建完成: 组合 %s，+%s ~%s", device.hostname, rows, created, updated)
        return (created, updated)

    created, updated, candidate_ids = reset_device(device.pk, first_flows)
    total_created, total_updated, total_chunks = created, updated, 1
    pending = second
    while pending is not None:
        fields, count = pending
        c, u = upsert_flows(decode_batch(fields).flows)
        total_created += c
        total_updated += u
        rows += count
        total_chunks += 1
        pending = next(chunks, None)
    # 末片写完再清理本轮未再命中的旧流（与多片消息链路同语义）
    prune_empty_flows(candidate_ids)
    logger.info(
        "设备 %s AccessFlow 重建完成: 组合 %s 分片 %d，+%s ~%s（清理候选 %d）",
        device.hostname,
        rows,
        total_chunks,
        total_created,
        total_updated,
        len(candidate_ids),
    )
    return (total_created, total_updated)
