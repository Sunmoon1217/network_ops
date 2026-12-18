"""跨域的结构化配置加载：读文件（JSON / YAML / CSV）→ pydantic 严格校验。

放在 ``netops/`` 的理由与 ``schema.py`` 同类：这是跨 app 的项目级约定。各域定义自己的
模型并显式调用 ``load_config_file``，基建**不持有任何域模型、也不做配置注册表**——避免
隐式依赖与启动顺序问题。

三条边界：

- **不读环境变量**：可被 env 覆盖的单值只在 ``settings/base.py`` 定义，由调用方决定是否
  传给 loader；当前链路配置没有这类单值项。
- **不做进程内缓存**：配置文件很小、读取频率低（链路每 3 分钟一次），要热更新时显式重读；
  以后真需要再加 mtime 缓存并暴露 ``reload()``。
- **不带域语义**：这里只管「把文件读成一个结构」，字段含义与业务规则一律留给各域模型。
  CSV 只有字符串，所以开关列用 ``LooseBool`` 归一，空单元格视为「该列缺省」（走字段默认值）。
"""

import csv
import io
import json
from pathlib import Path
from typing import Annotated, Any, TypeVar

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError

__all__ = [
    "ConfigError",
    "LooseBool",
    "StrictModel",
    "detect_config_format",
    "load_config_file",
    "resolve_config_path",
]

T = TypeVar("T", bound=BaseModel)

CONFIG_FORMATS = ("json", "yaml", "csv")
SUFFIX_FORMATS = {".json": "json", ".yaml": "yaml", ".yml": "yaml", ".csv": "csv"}
TRUE_VALUES = frozenset({"1", "true", "yes", "y", "on"})
FALSE_VALUES = frozenset({"0", "false", "no", "n", "off"})


class ConfigError(ValueError):
    """配置文件缺失、不可解析或字段非法。"""


class StrictModel(BaseModel):
    """配置文件基类：未知字段直接报错（拼错 ``enabled`` 不会被静默忽略），类型严格。"""

    model_config = ConfigDict(extra="forbid", strict=True)


def _parse_bool(value: Any) -> Any:
    """开关列的宽松写法（CSV 只能给字符串）：``true/1/yes/y/on`` 与 ``false/0/no/n/off`` 归一成 bool。"""
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in TRUE_VALUES:
            return True
        if lowered in FALSE_VALUES:
            return False
    return value


LooseBool = Annotated[bool, BeforeValidator(_parse_bool)]
"""开关字段类型：JSON/YAML 写真正的 bool，CSV 写 ``true``/``1``/``yes`` 这类字符串也能认。"""


def resolve_config_path(path: str | Path) -> Path:
    """相对路径按 ``settings.BASE_DIR`` 解析，不依赖进程 CWD。"""
    from django.conf import settings

    file = Path(path)
    return file if file.is_absolute() else settings.BASE_DIR / file


def detect_config_format(path: str | Path, file_format: str | None = None) -> str:
    """确定解析方式：显式 ``file_format`` 优先，否则按扩展名；两者都给不出就报错。"""
    if file_format:
        if file_format not in CONFIG_FORMATS:
            raise ConfigError(f"不支持的配置格式: {file_format}（可选 {'/'.join(CONFIG_FORMATS)}）")
        return file_format
    suffix = Path(path).suffix.lower()
    if suffix not in SUFFIX_FORMATS:
        raise ConfigError(f"无法从扩展名识别配置格式: {path}（支持 {', '.join(sorted(SUFFIX_FORMATS))}，或用 --format 指定）")
    return SUFFIX_FORMATS[suffix]


def load_config_file(path: str | Path, model: type[T], *, rows_key: str | None = None, file_format: str | None = None) -> T:
    """读配置文件并用 ``model`` 严格校验（JSON / YAML / CSV）。

    ``rows_key``：文件顶层是记录数组时（CSV 天然如此，JSON/YAML 也可裸写数组），用它包成
    ``{rows_key: [...]}`` 再校验；不给则要求文件本身就是模型对应的对象。
    任何读取 / 解析 / 校验失败都转成 ``ConfigError``，消息带文件路径。
    """
    file = resolve_config_path(path)
    fmt = detect_config_format(file, file_format)
    data = _READERS[fmt](file)
    if rows_key and isinstance(data, list):
        data = {rows_key: data}
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{file}: 字段校验失败: {exc}") from exc


def _read_json(file: Path) -> Any:
    """读 JSON 文件；不可读 / 不是合法 JSON 都抛 ``ConfigError``。"""
    raw = _read_text(file)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"配置文件不是合法 JSON: {file}: {exc}") from exc


def _read_yaml(file: Path) -> Any:
    """读 YAML（``safe_load``，不实例化任意对象）；空文件按解析失败处理。"""
    raw = _read_text(file)
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigError(f"配置文件不是合法 YAML: {file}: {exc}") from exc
    if data is None:
        raise ConfigError(f"配置文件内容为空: {file}")
    return data


def _read_csv(file: Path) -> list[dict[str, str]]:
    """读 CSV 成记录列表：``utf-8-sig`` 兼容 Excel 导出的 BOM，空单元格丢弃（走字段默认值），整行空白跳过。"""
    raw = _read_text(file, encoding="utf-8-sig")
    rows: list[dict[str, str]] = []
    for index, raw_row in enumerate(csv.DictReader(io.StringIO(raw)), start=2):
        if raw_row.get(None):
            raise ConfigError(f"配置文件第 {index} 行列数超过表头: {file}")
        row: dict[str, str] = {}
        for key, value in raw_row.items():
            name = (key or "").strip()
            if not name:
                continue
            text = (value or "").strip()
            if text:
                row[name] = text
        if row:
            rows.append(row)
    return rows


def _read_text(file: Path, *, encoding: str = "utf-8") -> str:
    """读文本，统一把 OSError 转成带路径的 ``ConfigError``。"""
    try:
        return file.read_text(encoding=encoding)
    except OSError as exc:
        raise ConfigError(f"配置文件不可读: {file}（{exc}）") from exc


_READERS = {"json": _read_json, "yaml": _read_yaml, "csv": _read_csv}
