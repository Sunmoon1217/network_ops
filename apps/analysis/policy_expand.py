"""策略展开：把 Policy 的 src/dst/service 三个 M2M 展开成访问流（AccessFlow）并合并入库。

三个维度是笛卡尔积（≈343 行/策略），同一条访问流又可能出现在多台设备/多条策略上——
所以唯一键是归一化后的**十元组**（地址三段 ×2 + protocol/port/port2 + action），
``(device_id, policy_pk)`` 聚进同一行的 ``contexts``。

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
from django.db.models import Prefetch, Q
from django.utils import timezone

from analysis.models import AccessFlow

logger = getLogger(__name__)

#: 协议维度的「任意」哨兵（protocol 字段的合法取值之一）
ANY = "any"

#: 地址维度的「任意」哨兵三段：0.0.0.0/0。与显式的 0.0.0.0/0 子网同键——语义本就
#: 相同，聚到一行是期望行为（见 AccessFlow 的 docstring）
ANY_ADDR: tuple[str, int, str] = ("0.0.0.0", 0, "")

#: 按 key 分块查已存在行时的块大小：OR 出上千个键会把 SQL 撑爆
_CHUNK = 500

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


def expand_policy(policy) -> list[dict]:
    """一条策略 → 笛卡尔积展开结果。

    每个组合带**单条**上下文（本策略的）；同批/跨批的重复组合由 ``upsert_flows``
    按 ``contexts`` 的键聚合。
    """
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
    return [{"key": (*source, *destination, *service, action), "contexts": {context_key: context}} for source, destination, service in product(sources, destinations, services)]


def collect_device_flows(device) -> list[dict]:
    """一台设备的全部策略 → 按唯一键聚合后的展开结果（不含上下文摘除，那是入库的事）。"""
    from configs.models import AddressBook, Policy

    policies = (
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

    # 计时口径：查询 = 主表 + prefetch 取数，展开 = 笛卡尔积 + 聚合（纯 CPU）
    started = time.perf_counter()
    policy_list = list(policies)
    query_ms = (time.perf_counter() - started) * 1000

    merged: dict[ComboKey, dict] = {}
    expand_started = time.perf_counter()
    for policy in policy_list:
        for flow in expand_policy(policy):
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


def _key_query(keys: list[ComboKey]) -> Q:
    query = Q()
    for key in keys:
        query |= Q(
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
    return query


def _device_ids(contexts: dict) -> list[int]:
    return sorted({int(ctx["device_id"]) for ctx in contexts.values()})


def _policy_ids(contexts: dict) -> list[int]:
    return sorted({int(ctx["policy_pk"]) for ctx in contexts.values()})


def _touch(rows: list[AccessFlow]) -> None:
    """bulk_update 不走 pre_save，auto_now 的 updated_at 得自己填。"""
    now = timezone.now()
    for row in rows:
        row.updated_at = now
    AccessFlow.objects.bulk_update(rows, ["contexts", "device_ids", "policy_ids", "updated_at"], batch_size=500)


def upsert_flows(flows: Iterable[dict]) -> tuple[int, int]:
    """批量合并入库，返回 ``(新建行数, 变更行数)``。

    三步：同批按 key 聚合 → 分块查出已存在行（命中唯一约束索引）→ 内存合并
    contexts 后 bulk_create / bulk_update。contexts 没有实际变化的行不进 update。
    """
    merged: dict[ComboKey, dict] = {}
    for flow in flows:
        key: ComboKey = tuple(flow["key"])  # type: ignore[assignment]
        bucket = merged.setdefault(key, {"key": key, "contexts": {}})
        bucket["contexts"].update(flow["contexts"])
    if not merged:
        return (0, 0)

    existing: dict[ComboKey, AccessFlow] = {}
    keys = list(merged)
    fetch_started = time.perf_counter()
    for start in range(0, len(keys), _CHUNK):
        for row in AccessFlow.objects.filter(_key_query(keys[start : start + _CHUNK])):
            existing[_row_key(row)] = row
    fetch_ms = (time.perf_counter() - fetch_started) * 1000

    to_create: list[AccessFlow] = []
    to_update: list[AccessFlow] = []
    for key, data in merged.items():
        row = existing.get(key)
        contexts = dict(data["contexts"])
        if row is None:
            to_create.append(
                AccessFlow(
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
                    contexts=contexts,
                    device_ids=_device_ids(contexts),
                    policy_ids=_policy_ids(contexts),
                )
            )
            continue
        merged_contexts = {**row.contexts, **contexts}
        if merged_contexts == row.contexts:
            continue
        row.contexts = merged_contexts
        row.device_ids = _device_ids(merged_contexts)
        row.policy_ids = _policy_ids(merged_contexts)
        to_update.append(row)

    write_started = time.perf_counter()
    with transaction.atomic():
        if to_create:
            AccessFlow.objects.bulk_create(to_create, batch_size=500)
        if to_update:
            _touch(to_update)
    write_ms = (time.perf_counter() - write_started) * 1000
    logger.info(
        "[访问流计时] upsert 键=%d 查已存在=%dms 写库=%dms 新建=%d 更新=%d",
        len(keys),
        round(fetch_ms),
        round(write_ms),
        len(to_create),
        len(to_update),
    )
    return (len(to_create), len(to_update))


def remove_device_context(device_id: int, keep_flow_keys: set[ComboKey] | None = None) -> int:
    """把一台设备从所有行的 contexts 里摘掉，返回受影响行数（行空了就整行删除）。

    策略变更/删除后旧 context 必须先清，否则「遗漏 / 多开」审计会残留过期数据。
    ``keep_flow_keys`` 给了就保留行键在其中（十元组）的该设备上下文，这是 sync 幂等的
    关键——判据为什么必须是行键而不是 context 键，见 handbook/analysis.md。``None`` 表示全摘。
    """
    started = time.perf_counter()
    prefix = f"{device_id}:"
    to_update: list[AccessFlow] = []
    to_delete: list[int] = []
    for row in AccessFlow.objects.filter(device_ids__contains=[device_id]):
        keep_row = keep_flow_keys is not None and _row_key(row) in keep_flow_keys
        kept = {key: ctx for key, ctx in row.contexts.items() if keep_row or not key.startswith(prefix)}
        if len(kept) == len(row.contexts):
            continue
        if kept:
            row.contexts = kept
            row.device_ids = _device_ids(kept)
            row.policy_ids = _policy_ids(kept)
            to_update.append(row)
        else:
            to_delete.append(row.pk)

    with transaction.atomic():
        if to_update:
            _touch(to_update)
        if to_delete:
            AccessFlow.objects.filter(pk__in=to_delete).delete()
    logger.info(
        "[访问流计时] 摘残留 设备=%d 更新=%d 删除=%d 耗时=%dms",
        device_id,
        len(to_update),
        len(to_delete),
        round((time.perf_counter() - started) * 1000),
    )
    return len(to_update) + len(to_delete)


def sync_device(device_id: int, flows: list[dict]) -> tuple[int, int]:
    """把一台设备的访问流状态**同步**成 ``flows``：先合并写入，再摘除残留上下文。

    与「先删后建」的区别：重放同一批数据时两步都是空操作（真幂等，行 pk 不抖动，
    created 不虚高）；策略改了则是新键并入、旧键残留被摘掉。整段一个事务——中途
    失败不会留下「合了一半」的残局。设备没有策略时等价于清理。
    """
    keep_flow_keys = {tuple(flow["key"]) for flow in flows}
    with transaction.atomic():
        created, updated = upsert_flows(flows)
        remove_device_context(device_id, keep_flow_keys=keep_flow_keys)
    return (created, updated)


def rebuild_device(device) -> tuple[int, int]:
    """一台设备的完整重建（同步、进程内）：展开当前策略并同步进库。

    设备没有策略时等价于清理（把这台设备的残留上下文删干净）。
    """
    flows = collect_device_flows(device)
    created, updated = sync_device(device.pk, flows)
    logger.info("设备 %s AccessFlow 重建完成: 组合 %s，+%s ~%s", device.hostname, len(flows), created, updated)
    return (created, updated)
