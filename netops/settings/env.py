"""启动前配置层：dotenv、凭据链与启动级配置解析。

进程启动时还不能查库；本模块按 ``netops.config_schema`` 的 startup 项从 env / secret
文件解析出 ``STARTUP_VALUES``（settings 装配用）。运行级配置不在此读取，启动后由
``apps.core.config`` 从数据库现读。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from netops.config_schema import STARTUP_SPECS, SettingSpec

BASE_DIR = Path(__file__).resolve().parent.parent.parent
ENVS_DIR = BASE_DIR / "envs"

# 宿主直跑兜底加载 envs 文件；容器由 compose env_file 注入（真实进程环境变量永远优先）。
if os.environ.get("NETOPS_SKIP_DOTENV") != "1":
    load_dotenv(ENVS_DIR / "common.env")
    load_dotenv(ENVS_DIR / "db.env")


def _env_bool(name: str, default: bool) -> bool:
    """布尔环境变量：1/true/yes/on 为真；未设置或空串时用 default。"""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_list(name: str, default: str = "") -> list[str]:
    """逗号分隔的环境变量 → 列表（去空白、丢空项）；未设置时用 default。"""
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


def _read_secret_file(name: str) -> str:
    """读取 ``<name>_FILE`` 指向的凭据文件（strip 内容），失败抛 ImproperlyConfigured。"""
    from django.core.exceptions import ImproperlyConfigured

    path = os.environ.get(f"{name}_FILE")
    if not path:
        raise AssertionError("_read_secret_file 只应在 *_FILE 已设置时调用")
    file = Path(path)
    if not file.is_absolute():
        file = BASE_DIR / file
    searched = None
    if str(file) == f"/run/secrets/{file.name}":
        host_file = ENVS_DIR / "secrets" / file.name
        searched = f"/run/secrets/{file.name} 或 {host_file}"
        if host_file.is_file():
            file = host_file
    try:
        return file.read_text(encoding="utf-8").strip()
    except OSError as exc:
        hint = f"（宿主应存在 envs/secrets/{file.name}，或 bash envs/secrets/generate.sh 生成）" if searched else ""
        raise ImproperlyConfigured(f"{name}_FILE={path} 读取失败{hint}：{exc}") from exc


def _env_or_file(name: str, default: str = "") -> str:
    """读配置值：`<NAME>_FILE` 文件 > 同名环境变量 > default。

    `*_FILE` 指到 /run/secrets/* 时做双位置解析：envs/secrets/<同名> 存在则**优先**
    （宿主直跑），否则用原路径（容器 secrets）；两处都读不到抛 ImproperlyConfigured。
    内容 strip()，与 postgres 官方 entrypoint 的 $(cat file) 行为一致。
    详见 handbook/settings.md「凭据链」。
    """
    if os.environ.get(f"{name}_FILE"):
        return _read_secret_file(name)
    return os.environ.get(name, default)


def _explicit_raw(spec: SettingSpec) -> str | None:
    """显式提供的原始值：*_FILE（凭据链）或同名环境变量；未提供返回 None。"""
    if spec.file_fallback and os.environ.get(f"{spec.key}_FILE"):
        return _read_secret_file(spec.key)
    if spec.key in os.environ:
        return os.environ[spec.key]
    return None


def _coerce(spec: SettingSpec, raw: str | None, default: Any) -> Any:
    """把 env 原始串按 schema 转成目标类型；非法值抛 ImproperlyConfigured。"""
    from django.core.exceptions import ImproperlyConfigured

    if spec.type == "bool":
        if raw is None or raw == "":
            return default
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if spec.type == "int":
        if raw is None:
            return default
        try:
            return int(raw)
        except (TypeError, ValueError) as exc:
            raise ImproperlyConfigured(f"{spec.key} 必须是整数，当前={raw!r}") from exc
    if spec.type == "list":
        if raw is None:
            return list(default) if isinstance(default, list) else []
        if raw.strip().startswith(("[", "{")):
            # JSON 数组/对象口径的 list 配置（如设备分组），整串解析
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                raise ImproperlyConfigured(f"{spec.key} 必须是逗号分隔或合法 JSON，当前={raw!r}") from exc
            if not isinstance(parsed, list):
                parsed = [parsed]
            return parsed
        return [item.strip() for item in raw.split(",") if item.strip()]
    value = str(default) if raw is None else raw
    if spec.normalize == "lower":
        return value.lower()
    if spec.normalize == "upper":
        return value.upper()
    return value


def _startup_default(spec: SettingSpec, env_name: str, values: dict[str, Any]) -> Any:
    """启动级配置的代码默认值：处理依赖其他配置的默认（端口 / 仓库路径 / prod 硬覆盖）。"""
    if spec.key == "DB_PORT":
        return 5432 if values.get("DB_ENGINE") == "postgresql" else 3306
    if spec.key == "CONFIG_REPO_PATH":
        return str(BASE_DIR / "data" / "config_repo")
    if spec.key == "DJANGO_DEBUG" and env_name == "prod":
        return False
    return spec.default_for(env_name)


def _resolve_startup() -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """解析全部 startup 配置，返回 (当前值, 代码默认值, 来源)。"""
    env_name = os.environ.get("DJANGO_ENV", "dev")
    values: dict[str, Any] = {}
    defaults: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for spec in STARTUP_SPECS:
        default = _startup_default(spec, env_name, values)
        defaults[spec.key] = default
        raw = _explicit_raw(spec)
        values[spec.key] = _coerce(spec, raw, default)
        sources[spec.key] = "env" if raw is not None else "default"
    if env_name == "prod":
        # DEBUG 是 prod 硬覆盖（不随后续 env 写法变化）；镜像值也要反映生效值。
        values["DJANGO_DEBUG"] = False
        sources["DJANGO_DEBUG"] = "default"
    return values, defaults, sources


STARTUP_VALUES, STARTUP_DEFAULTS, STARTUP_SOURCES = _resolve_startup()
