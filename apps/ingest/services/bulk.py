"""写库批量 upsert 的共用内核适配（大屏写库与巡检日统计共用）。"""

from __future__ import annotations

from core.bulk import sync_rows


def bulk_upsert(model, objs, key_fields: tuple[str, ...], update_fields: tuple[str, ...]) -> None:
    """按唯一键批量 upsert 对象（语义同逐条 ``update_or_create``）。

    实际写库走 ``core.bulk.sync_rows``（分片 + 只写变化行）；``update_fields`` 限定
    更新时比对 / 覆盖的字段，``bulk_create`` 不触发 ``auto_now``，涉及的时间字段由
    调用方在对象上显式赋值并放进 ``update_fields``。

    Args:
        model: 目标模型。
        objs: 待写入对象。
        key_fields: 唯一键字段名。
        update_fields: 更新时覆盖的字段。
    """
    rows = [{field.attname: getattr(obj, field.attname) for field in model._meta.concrete_fields if not field.primary_key and field.attname in obj.__dict__} for obj in objs]
    sync_rows(model, rows, key_fields=key_fields, write_fields=update_fields)
