"""运行级系统配置读取层与同步逻辑（存 ``core.ConfigSetting``，admin 维护）。

启动级配置在 ``netops.settings.env`` 从 env / secret 文件读取（启动阶段不能查库）；
运行级配置由本模块在启动后现读数据库：``get_int`` / ``get_str`` / ``get_bool`` / ``get_list``。
读取带短 TTL（``CACHE_TTL_SECONDS``）的进程内缓存，admin 改完最迟一个 TTL 生效；
DB 行缺失 / 类型非法回落代码默认值并告警，DB 临时不可用时优先返回上次缓存值。
"""

from __future__ import annotations

import time
from logging import getLogger
from typing import Any

from netops.config_schema import RUNTIME_SPECS, SETTINGS, STARTUP_SPECS, SettingSpec

from .crypto import InvalidToken, decrypt_secret, encrypt_secret

logger = getLogger("core.config")

#: 进程内短 TTL（秒）；admin 改完最迟一个 TTL 在其它进程生效
CACHE_TTL_SECONDS = 5.0

#: 运行级 key 的代码默认值（测试与展示用；按 DJANGO_ENV 档位求值用 spec.default_for）
SETTING_DEFAULTS: dict[str, Any] = {spec.key: spec.default for spec in RUNTIME_SPECS}
SETTING_HELP: dict[str, str] = {spec.key: spec.help for spec in RUNTIME_SPECS}
SETTING_KEY_CHOICES = [(spec.key, spec.key) for spec in RUNTIME_SPECS]

_INVALID = object()
_cache: dict[str, tuple[Any, float]] = {}


def clear_cache(key: str | None = None) -> None:
    """清空进程内配置缓存（可只清一个 key）；admin 保存与同步命令会调用。"""
    if key is None:
        _cache.clear()
    else:
        _cache.pop(key, None)


def _django_env() -> str:
    from django.conf import settings

    return getattr(settings, "DJANGO_ENV", "dev")


def _spec(key: str) -> SettingSpec:
    """取 runtime 配置声明；未知或非 runtime 的 key 直接报错（调用方硬编码键名）。"""
    spec = SETTINGS.get(key)
    if spec is None:
        raise KeyError(f"未知配置键：{key}")
    if spec.scope != "runtime":
        raise KeyError(f"配置键 {key} 不是运行级配置（scope={spec.scope}）")
    return spec


def _default(spec: SettingSpec) -> Any:
    return spec.default_for(_django_env())


def _coerce(spec: SettingSpec, value: Any) -> Any:
    """把 DB 值归一成 schema 类型；不合法返回哨兵。"""
    if spec.type == "bool":
        return value if isinstance(value, bool) else _INVALID
    if spec.type == "int":
        if isinstance(value, bool):
            return _INVALID
        if isinstance(value, int):
            return value
        try:
            return int(value)
        except (TypeError, ValueError):
            return _INVALID
    if spec.type == "str":
        return value.strip() if isinstance(value, str) else _INVALID
    if spec.type == "list":
        return value if isinstance(value, list) else _INVALID
    return _INVALID


def _read_db(spec: SettingSpec) -> tuple[bool, Any]:
    """读 DB 行，返回 (是否存在, 原始值)；secret 项读 secret_value 并解密。"""
    from core.models import ConfigSetting

    row = ConfigSetting.objects.filter(key=spec.key).first()
    if row is None:
        return False, None
    if spec.secret:
        return True, decrypt_secret(row.secret_value)
    return True, row.value


def get_value(key: str) -> Any:
    """读运行级配置当前值：DB > 代码默认值；带短 TTL 缓存。"""
    spec = _spec(key)
    now = time.monotonic()
    cached = _cache.get(key)
    if cached is not None and cached[1] > now:
        return cached[0]
    default = _default(spec)
    try:
        found, raw = _read_db(spec)
    except InvalidToken:
        logger.warning("配置 %s 密文无法解密，回落默认值", key)
        return default
    except Exception:
        logger.warning("读取运行级配置 %s 失败，%s", key, "使用上次缓存值" if cached is not None else "回落默认值", exc_info=True)
        return cached[0] if cached is not None else default
    if not found or raw is None:
        value = default
    else:
        coerced = _coerce(spec, raw)
        if coerced is _INVALID:
            logger.warning("配置 %s 的值类型非法（%r），回落默认值 %r", key, raw, default)
            value = default
        else:
            value = coerced
    _cache[key] = (value, now + CACHE_TTL_SECONDS)
    return value


def get_int(key: str) -> int:
    """读 int 口径运行级配置；key 类型不匹配直接抛 TypeError。"""
    spec = _spec(key)
    if spec.type != "int":
        raise TypeError(f"配置 {key} 不是 int 类型")
    return int(get_value(key))


def get_bool(key: str) -> bool:
    """读 bool 口径运行级配置；key 类型不匹配直接抛 TypeError。"""
    spec = _spec(key)
    if spec.type != "bool":
        raise TypeError(f"配置 {key} 不是 bool 类型")
    return bool(get_value(key))


def get_str(key: str) -> str:
    """读 str 口径运行级配置；key 类型不匹配直接抛 TypeError。"""
    spec = _spec(key)
    if spec.type != "str":
        raise TypeError(f"配置 {key} 不是 str 类型")
    return str(get_value(key))


def get_list(key: str) -> list[Any]:
    """读 list 口径运行级配置；key 类型不匹配直接抛 TypeError。"""
    spec = _spec(key)
    if spec.type != "list":
        raise TypeError(f"配置 {key} 不是 list 类型")
    return list(get_value(key))


def _runtime_env_override(spec: SettingSpec) -> tuple[bool, Any]:
    """取运行级配置的首播 env 覆盖值（只读显式环境变量，不读 DB）。"""
    from netops.settings.env import _coerce, _explicit_raw

    raw = _explicit_raw(spec)
    if raw is None:
        return False, None
    try:
        return True, _coerce(spec, raw, _default(spec))
    except Exception as exc:
        logger.warning("环境变量 %s 值非法（%r），首播改用默认值：%s", spec.key, raw, exc)
        return False, None


def _write_values(spec: SettingSpec, *, value: Any, default_value: Any, source: str, scope: str) -> dict[str, Any]:
    """把一项配置转成 ConfigSetting 字段；secret 加密写 secret_value，value 留空。"""
    fields: dict[str, Any] = {"scope": scope, "source": source}
    if spec.secret:
        fields["value"] = None
        fields["secret_value"] = encrypt_secret(value if value is None else str(value))
        fields["default_value"] = None
    else:
        fields["value"] = value
        fields["secret_value"] = None
        fields["default_value"] = default_value
    return fields


def sync_configs(*, dry_run: bool = False) -> dict[str, int]:
    """把全部配置的默认值 / 环境变量覆盖写入 ``core.ConfigSetting``。

    规则：
    - startup：按当前启动快照刷新镜像（DB 行只读，启动读取仍走 env/settings）；
    - runtime：首次播种——行不存在时用 env 显式值（无则代码默认值）插入；
      已有行一律不覆盖（保护 admin 修改），只补全 scope / default_value。
    """
    from django.db import transaction

    from core.models import ConfigSetting
    from netops.settings.env import STARTUP_DEFAULTS, STARTUP_SOURCES, STARTUP_VALUES

    counts = {"created": 0, "updated": 0, "unchanged": 0}
    with transaction.atomic():
        for spec in STARTUP_SPECS:
            effective = STARTUP_VALUES[spec.key]
            fields = _write_values(
                spec,
                value=effective,
                default_value=STARTUP_DEFAULTS[spec.key],
                source=STARTUP_SOURCES[spec.key],
                scope="startup",
            )
            row = ConfigSetting.objects.filter(key=spec.key).first()
            if dry_run:
                counts["created" if row is None else "updated"] += 1
                continue
            if row is None:
                ConfigSetting.objects.create(key=spec.key, **fields)
                counts["created"] += 1
            else:
                for field, field_value in fields.items():
                    setattr(row, field, field_value)
                row.save()
                counts["updated"] += 1

        for spec in RUNTIME_SPECS:
            default_value = _default(spec)
            row = ConfigSetting.objects.filter(key=spec.key).first()
            if row is not None:
                fields: dict[str, Any] = {}
                if row.scope != "runtime":
                    fields["scope"] = "runtime"
                if row.default_value != default_value and not spec.secret:
                    fields["default_value"] = default_value
                if fields and not dry_run:
                    for field, field_value in fields.items():
                        setattr(row, field, field_value)
                    row.save()
                counts["unchanged"] += 1
                continue
            explicit, env_value = _runtime_env_override(spec)
            value = env_value if explicit else default_value
            fields = _write_values(
                spec,
                value=value,
                default_value=default_value,
                source="env" if explicit else "default",
                scope="runtime",
            )
            if not dry_run:
                ConfigSetting.objects.create(key=spec.key, **fields)
            counts["created"] += 1

    if not dry_run:
        clear_cache()
    return counts
