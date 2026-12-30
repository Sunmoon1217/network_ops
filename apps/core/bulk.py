"""按自然键批量写库的共用内核：分片 → 读旧 → 内存比对 → 只写差异。

配置保存（``configs`` Saver 的 ``bulk_upsert``）、大屏 / 巡检写库（``ingest``）与
软资产归并（``assets.services.softasset``，用 ``build_create`` 钩子先建 CI）共用这一份
实现；访问流重建是集合 diff（删多余 + 插缺失、按策略组切签名），保留专用实现。
边界见 handbook/ingest.md「批量同步内核」。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

#: 每片行数：只决定读写批次与事务边界，模型行互不依赖、切点不承载业务语义
SHARD_SIZE = 500

_MISSING = object()


def _load_existing(
    model,
    chunk: list[tuple[tuple, dict]],
    key_fields: tuple[str, ...],
    scope: dict[str, Any],
    select_related: tuple[str, ...],
) -> dict[tuple, Any]:
    """按片内键集取旧行：每个键字段一个 ``__in`` 过滤再求交（可吃索引、结果是超集），内存按完整键精确匹配。"""
    query = Q()
    for field in key_fields:
        values = {row.get(field) for _key, row in chunk}
        field_query = Q()
        non_null = [value for value in values if value is not None]
        if non_null:
            field_query |= Q(**{f"{field}__in": non_null})
        if None in values:
            field_query |= Q(**{f"{field}__isnull": True})
        query &= field_query
    queryset = model.objects.filter(query, **scope) if scope else model.objects.filter(query)
    if select_related:
        queryset = queryset.select_related(*select_related)
    return {tuple(getattr(obj, field) for field in key_fields): obj for obj in queryset}


def sync_rows(
    model,
    rows: Sequence[dict[str, Any]],
    *,
    key_fields: tuple[str, ...],
    scope: dict[str, Any] | None = None,
    write_fields: tuple[str, ...] | None = None,
    shard_size: int = SHARD_SIZE,
    convert: Callable[[dict[str, Any], Any | None], dict[str, Any]] | None = None,
    select_related: tuple[str, ...] = (),
    build_create: Callable[[list[dict[str, Any]]], list[Any]] | None = None,
    on_change: Callable[[list[dict[str, Any]]], None] | None = None,
) -> tuple[int, int, int]:
    """按自然键同步一批行，返回 ``(created, updated, unchanged)``。

    - 同批同键后者覆盖（与逐条 upsert 一致），先去重再分片；
    - 每片一个事务：按片内键集读旧 → 内存逐字段比对 → ``bulk_create`` 新行、
      变化行只 ``bulk_update`` 变化列；``updated`` 只计值真正变化的行，值未变的行不写；
    - ``scope`` 是固定归属条件（如 ``{"device": device}``），同时用于读旧过滤与新建行字段；
    - ``write_fields`` 限定更新时比对 / 写入的字段（缺省为 payload 里除键与 ``scope``
      外的全部字段）；新建行仍用完整 payload；
    - ``convert(row, instance)`` 在判旧前校验 / 转换 payload，``instance`` 是旧行
      （新行为 ``None``）；
    - ``select_related`` 传给读旧查询（``convert`` 里要访问关联对象时用，避免逐行查询）；
    - ``build_create(payloads)`` 接管新行构造（如新建行要伴随其它表写入），返回待
      ``bulk_create`` 的模型实例列表；缺省按 ``model(**scope, **payload)`` 构造；
    - ``on_change(events)`` 在每片写库后（同一事务内）收到本片事件批：
      ``{"action": "create", "key": key, "payload": payload}`` 与
      ``{"action": "update", "key": key, "changed": {field: new}, "old": {field: old}}``；
    - 模型有 ``updated_at`` 且变化行未覆盖它时，由内核填当前时间。
    """
    if not rows:
        return (0, 0, 0)

    deduped: dict[tuple, dict[str, Any]] = {}
    for row in rows:
        deduped[tuple(row.get(field) for field in key_fields)] = row
    if not deduped:
        return (0, 0, 0)

    scope = dict(scope or {})
    created = updated = unchanged = 0
    items = list(deduped.items())
    size = max(1, shard_size)
    for start in range(0, len(items), size):
        chunk = items[start : start + size]
        with transaction.atomic():
            existing = _load_existing(model, chunk, key_fields, scope, select_related)
            to_create: list[dict[str, Any]] = []
            to_update: list[Any] = []
            update_fields: set[str] = set()
            events: list[dict[str, Any]] = []
            for key, row in chunk:
                instance = existing.get(key)
                payload = dict(convert(row, instance) if convert is not None else row)
                fields = write_fields if write_fields is not None else tuple(field for field in payload if field not in key_fields and field not in scope)
                if instance is None:
                    to_create.append(payload)
                    if on_change is not None:
                        events.append({"action": "create", "key": key, "payload": payload})
                    continue
                changed: dict[str, Any] = {}
                for field in fields:
                    if field in key_fields or field in scope or field not in payload:
                        continue
                    value = payload[field]
                    current = getattr(instance, field, _MISSING)
                    if current is _MISSING or current != value:
                        changed[field] = value
                if not changed:
                    unchanged += 1
                    continue
                old_values = {field: getattr(instance, field, _MISSING) for field in changed}
                for field, value in changed.items():
                    setattr(instance, field, value)
                    update_fields.add(field)
                to_update.append(instance)
                updated += 1
                if on_change is not None:
                    events.append({"action": "update", "key": key, "changed": changed, "old": old_values})
            if to_create:
                if build_create is not None:
                    objects = build_create(to_create)
                else:
                    objects = [model(**scope, **{key: value for key, value in payload.items() if key not in scope}) for payload in to_create]
                model.objects.bulk_create(objects, batch_size=size)
                created += len(objects)
            if to_update:
                if hasattr(model, "updated_at") and "updated_at" not in update_fields:
                    now = timezone.now()
                    for obj in to_update:
                        obj.updated_at = now
                    update_fields.add("updated_at")
                model.objects.bulk_update(to_update, sorted(update_fields), batch_size=size)
            if on_change is not None and events:
                on_change(events)
    return (created, updated, unchanged)
