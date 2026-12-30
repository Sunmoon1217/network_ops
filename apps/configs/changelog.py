"""配置变更记录：把同步内核的差异事件写入 ``ConfigChange``。

记录开关走 ContextVar：``configs`` 的 Saver 在 ``bulk_upsert`` 里读取，
由 ``ingest.pipeline`` 在整次分发前按「是否老设备 / 是否全量重建」设置。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from django.db import models as django_models

_RECORDING: ContextVar[bool] = ContextVar("config_change_recording", default=False)

_ACTION_CREATE = "create"
_ACTION_UPDATE = "update"
_ACTION_DELETE = "delete"


@contextmanager
def record_config_changes(enabled: bool):
    """在上下文内开启 / 关闭配置变更记录。"""
    token = _RECORDING.set(enabled)
    try:
        yield
    finally:
        _RECORDING.reset(token)


def is_recording() -> bool:
    """当前上下文是否记录配置变更。"""
    return _RECORDING.get()


def is_first_ingest(device) -> bool:
    """设备是否还没有任何配置行（新设备首次录入）。"""
    from configs.models.base import ConfigBase

    return not any(model.objects.filter(device=device).exists() for model in ConfigBase.__subclasses__())


def _json_safe(value: Any) -> Any:
    """把变更值转成可存 JSON 的形态：模型实例取主键，其余不可序列化值转字符串。"""

    def _default(obj):
        if isinstance(obj, django_models.Model):
            return obj.pk
        return str(obj)

    return json.loads(json.dumps(value, default=_default))


def _object_key(key_fields: tuple[str, ...], key: tuple) -> str:
    """自然键的可读串（如 ``vid=10``），超长截断到字段上限。"""
    parts = [f"{field}={value}" for field, value in zip(key_fields, key) if value is not None]
    return ",".join(parts)[:255]


def make_change_recorder(device, model, key_fields: tuple[str, ...]):
    """构造 ``sync_rows`` 的 ``on_change`` 回调：把事件批次写成 ``ConfigChange`` 行。"""
    from configs.models import ConfigChange

    model_name = model.__name__

    def record(events: Sequence[Mapping[str, Any]]) -> None:
        rows = []
        for event in events:
            if event["action"] == _ACTION_CREATE:
                changes = {field: {"old": None, "new": _json_safe(value)} for field, value in event["payload"].items() if field not in key_fields}
            elif event["action"] == _ACTION_UPDATE:
                changes = {field: {"old": _json_safe(event["old"][field]), "new": _json_safe(value)} for field, value in event["changed"].items()}
            elif event["action"] == _ACTION_DELETE:
                changes = {field: {"old": _json_safe(value), "new": None} for field, value in event["old"].items()}
            else:
                continue
            rows.append(
                ConfigChange(
                    device=device,
                    model=model_name,
                    object_key=_object_key(key_fields, event["key"]),
                    action=event["action"],
                    changes=changes,
                )
            )
        if rows:
            ConfigChange.objects.bulk_create(rows, batch_size=500)

    return record
