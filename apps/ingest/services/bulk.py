"""写库批量 upsert 的共用实现（大屏写库与巡检日统计共用）。

按唯一键一次 SELECT 拆分新建 / 更新，再 bulk_create + bulk_update，模式与
``configs`` Saver 的 ``bulk_upsert`` 一致，MySQL / PG 双后端通用。
"""

from __future__ import annotations


def bulk_upsert(model, objs, key_fields: tuple[str, ...], update_fields: tuple[str, ...]) -> None:
    """按唯一键批量 upsert 对象。

    与逐条 ``update_or_create`` 最终态一致（同批重复键后来者覆盖）。``bulk_create``
    不触发 ``auto_now``，涉及的时间字段由调用方在对象上显式赋值并放进 ``update_fields``。

    Args:
        model: 目标模型。
        objs: 待写入对象。
        key_fields: 唯一键字段名。
        update_fields: 更新时覆盖的字段。
    """
    deduped: dict[tuple, object] = {}
    for obj in objs:
        deduped[tuple(getattr(obj, field) for field in key_fields)] = obj
    rows = list(deduped.values())
    if not rows:
        return

    # 按「每个键字段的取值集合 AND __in」取候选：唯一索引前导列可吃，超集部分在内存里对掉
    filters = {f"{field}__in": list({getattr(obj, field) for obj in rows}) for field in key_fields}
    existing = {tuple(getattr(obj, field) for field in key_fields): obj for obj in model.objects.filter(**filters)}

    to_create: list = []
    to_update: list = []
    for obj in rows:
        key = tuple(getattr(obj, field) for field in key_fields)
        current = existing.get(key)
        if current is None:
            to_create.append(obj)
        else:
            for field in update_fields:
                setattr(current, field, getattr(obj, field))
            to_update.append(current)

    if to_create:
        model.objects.bulk_create(to_create, batch_size=500)
    if to_update:
        model.objects.bulk_update(to_update, list(update_fields), batch_size=500)
