"""Saver 基类 - 自动注册"""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from logging import getLogger
from typing import Any

from core.bulk import sync_rows

logger = getLogger(__name__)

#: 差量删除的 pk__in 批量（单条 SQL 参数上限）
_PRUNE_BATCH = 500


def _delete_snapshot(model, obj, key_fields: tuple[str, ...]) -> dict:
    """删除事件的旧值快照：模型字段名 → 值（跳过主键、device、时间戳与键字段）。"""
    snapshot = {}
    for field in model._meta.concrete_fields:
        if field.primary_key or field.auto_created or field.name in ("device", "created_at", "updated_at"):
            continue
        if field.name in key_fields or field.attname in key_fields:
            continue
        snapshot[field.name] = getattr(obj, field.attname)
    return snapshot


def as_list(value: Any) -> list:
    """统一成列表。

    TTP 只解析到一条记录时给出的是 dict 而不是 list，直接遍历会拿到 key 字符串，
    导致 saver 里 item.get(...) 抛 AttributeError。
    """
    if not value:
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return value
    return []


#: 各厂商禁用词形（2026-09 统一模板后，模板产出只有 int 0/1，本集合服务手工
#: payload 与旧 config_json 的 str 形态）：enable/disable/enabled/disabled/1/0/...
_STATUS_OFF = {"0", "false", "no", "off", "down", "disable", "disabled"}


def status_enabled(item: dict, *legacy_keys: str, default: bool = True) -> bool:
    """启停状态双轨解析——新旧形态并存期的统一入口。

    新形态是模板统一后的 ``enabled`` int 0/1；旧/手工形态是 legacy 键
    （``status`` / ``rule_status`` / ``pool_status`` / ``member_status``）的 str。
    都没有时用 ``default``，给手工 payload 兜底。详见 handbook/ingest.md
    """
    val = item.get("enabled")
    if val is None:
        for key in legacy_keys:
            if item.get(key) is not None:
                val = item[key]
                break
    if val is None:
        return default
    if isinstance(val, str):
        text = val.strip().lower()
        return default if text == "" else text not in _STATUS_OFF
    return bool(val)


class BaseSaver(ABC):
    """基类：子类定义 device_types、keys 与 model_paths 即自动注册。

    ``save()`` 是模板方法，先经 ``configs.mapping.normalize_config`` 归一键与字段，
    子类 ``_save`` 只读规范字段。三个类属性的契约见 handbook/ingest.md
    """

    device_types: list[str] = []
    keys: list[str] = []
    # 写入的模型，如 ["configs.models.Route", "configs.models.Vrf"]（字符串避免
    # 在类体里引用模型：savers 的 import 时机早于 app registry 就绪是不可控的）
    model_paths: list[str] = []

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if cls.device_types and cls.keys:
            from .registry import _registry

            for dt in cls.device_types:
                for key in cls.keys:
                    _registry[(dt, key)] = cls

    def save(self, device, parsed_data: dict) -> tuple[int, int]:
        """归一化后交给 :meth:`_save`，返回 (created_count, updated_count)。

        所有调用路径（pipeline、Celery 存储、命令重跑、测试直调）都从这里
        进入；归一放在这一口而不是 pipeline，保证绕过分发直调 ``save`` 的
        调用方拿到同样的规范结构。
        """
        from configs.mapping import normalize_config

        return self._save(device, normalize_config(parsed_data))

    @abstractmethod
    def _save(self, device, parsed_data: dict) -> tuple[int, int]:
        """保存数据（``parsed_data`` 已是规范键 + 规范字段），返回 (created, updated)"""

    def _safe_int(self, value: Any) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (ValueError, TypeError):
            return None

    def _safe_ip(self, value: Any) -> str | None:
        """GenericIPAddressField 不接受空串和非法值，统一在这里清洗。委托给 ``netops.utils.ip.canon_ip_or_none``。"""
        from netops.utils.ip import canon_ip_or_none

        return canon_ip_or_none(value)

    def _leaf(self, value: Any) -> str:
        """取 F5 路径名字的末段：``/Common/pool_web`` → ``pool_web``。

        库里名称字段存末段，关联依赖两边一致；清理原因见 handbook/ingest.md
        """
        return str(value or "").strip().strip('"').rstrip("/").rsplit("/", 1)[-1]

    def _leaf_list(self, value: Any) -> list[str]:
        """对名字列表逐个取末段；单值也接受。"""
        items = [value] if isinstance(value, str) else as_list(value)
        return [self._leaf(item) for item in items if item]

    def upsert(self, serializer_cls, model, device, lookup: dict, payload: dict) -> bool:
        """用序列化器 upsert 一条记录，返回是否新建。

        ``partial=True`` 只覆盖配置里出现的字段；``device`` 必须放进 payload，
        否则 ``UniqueTogetherValidator`` 在 create 时过不了校验。
        """
        instance = model.objects.filter(device=device, **lookup).first()
        serializer = serializer_cls(instance, data={**payload, "device": device.pk}, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return instance is None

    def bulk_upsert(
        self,
        model,
        device,
        rows: list[dict],
        *,
        key_fields: tuple[str, ...],
        serializer_cls=None,
        prune: bool = False,
        prune_scope: dict[str, Any] | None = None,
    ) -> tuple[int, int]:
        """按自然键批量同步，返回 ``(新建数, 真实变化行数)``。

        走共用内核 ``core.bulk.sync_rows``：按行分片（每片一个事务、按片内键集读旧）
        → 内存逐字段比对 → 新建 ``bulk_create``、变化行只 ``bulk_update`` 变化列。
        语义同 ``upsert``（按 ``key_fields`` 定位、只覆盖 payload 里出现的字段）；
        给了 ``serializer_cls`` 就逐行走序列化器校验（与 ``upsert`` 共用同一套字段
        规则）；不支持 M2M。``prune=True`` 时在本设备范围内删掉本次键集合之外
        的旧行（``rows`` 为空时不删，避免解析空产出误删；子表清空请直接调
        ``prune_missing``）。分片与比对口径见 handbook/ingest.md「批量同步内核」
        """
        from configs.changelog import is_recording, make_change_recorder

        scope = {"device": device}

        def convert(row: dict, instance) -> dict:
            """序列化器校验并丢弃 ``device``：新建行由 ``scope`` 统一指定，避免重复传参。"""
            payload = dict(row)
            if serializer_cls is not None:
                serializer = serializer_cls(instance, data={**payload, "device": device.pk}, partial=True)
                serializer.is_valid(raise_exception=True)
                payload = dict(serializer.validated_data)
            payload.pop("device", None)
            return payload

        on_change = make_change_recorder(device, model, tuple(key_fields)) if is_recording() else None
        created, updated, _unchanged = sync_rows(model, rows, key_fields=key_fields, scope=scope, convert=convert, on_change=on_change)
        if prune and rows:
            self.prune_missing(model, device, rows, key_fields=tuple(key_fields), scope=prune_scope)
        return (created, updated)

    def prune_missing(
        self,
        model,
        device,
        rows: Iterable[dict],
        *,
        key_fields: tuple[str, ...],
        scope: dict[str, Any] | None = None,
    ) -> int:
        """删除设备下不在本批键集合里的旧行，返回删除数。

        只在 Saver 收到对应配置段时调用（段整个缺失不触发，避免模板无产出或
        解析失败时误删）；``scope`` 是额外归属过滤（如某个 VRF 下的路由）。
        删除也受配置变更记录开关控制（写 ``ConfigChange`` 的 ``delete`` 事件）。
        """
        key_fields = tuple(key_fields)
        wanted = {tuple(row.get(field) for field in key_fields) for row in rows}
        queryset = model.objects.filter(device=device)
        if scope:
            queryset = queryset.filter(**scope)
        current = {tuple(getattr(obj, field) for field in key_fields): obj for obj in queryset}
        stale = [obj for key, obj in current.items() if key not in wanted]
        if not stale:
            return 0
        from configs.changelog import is_recording, make_change_recorder

        if is_recording():
            events = [
                {
                    "action": "delete",
                    "key": tuple(getattr(obj, field) for field in key_fields),
                    "old": _delete_snapshot(model, obj, key_fields),
                }
                for obj in stale
            ]
            make_change_recorder(device, model, key_fields)(events)
        ids = [obj.pk for obj in stale]
        for start in range(0, len(ids), _PRUNE_BATCH):
            model.objects.filter(pk__in=ids[start : start + _PRUNE_BATCH]).delete()
        return len(stale)
