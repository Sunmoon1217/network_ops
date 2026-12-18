"""``netops.config``：结构化配置（JSON / YAML / CSV）的读取、严格校验与路径解析。"""

import csv
import json
from pathlib import Path

import pytest
from django.conf import settings

from netops.config import (
    ConfigError,
    LooseBool,
    StrictModel,
    detect_config_format,
    load_config_file,
    resolve_config_path,
)


class _Demo(StrictModel):
    name: str
    count: int


class _Row(StrictModel):
    name: str
    enabled: LooseBool = True


class _Doc(StrictModel):
    targets: list[_Row]


def _write(tmp_path: Path, data, name: str = "demo.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_loads_valid_json(tmp_path):
    config = load_config_file(_write(tmp_path, {"name": "x", "count": 1}), _Demo)

    assert config.name == "x"
    assert config.count == 1


def test_rejects_unknown_field(tmp_path):
    """拼错的字段必须报错，不能被静默忽略。"""
    with pytest.raises(ConfigError, match="字段校验失败"):
        load_config_file(_write(tmp_path, {"name": "x", "count": 1, "extra": True}), _Demo)


def test_rejects_wrong_type_strictly(tmp_path):
    with pytest.raises(ConfigError, match="count"):
        load_config_file(_write(tmp_path, {"name": "x", "count": "1"}), _Demo)


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="不可读"):
        load_config_file(tmp_path / "missing.json", _Demo)


def test_bad_json(tmp_path):
    path = tmp_path / "demo.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(ConfigError, match="JSON"):
        load_config_file(path, _Demo)


def test_relative_path_resolves_against_base_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "BASE_DIR", tmp_path)
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf" / "demo.json").write_text(json.dumps({"name": "x", "count": 1}), encoding="utf-8")

    assert resolve_config_path("conf/demo.json") == tmp_path / "conf" / "demo.json"
    assert load_config_file("conf/demo.json", _Demo).name == "x"


def test_loads_yaml_object(tmp_path):
    path = tmp_path / "demo.yaml"
    path.write_text("name: x\ncount: 2\n", encoding="utf-8")

    assert load_config_file(path, _Demo).count == 2


def test_loads_yaml_rows_with_rows_key(tmp_path):
    """YAML 顶层裸数组 + rows_key：等价于 {"targets": [...]}。"""
    path = tmp_path / "rows.yaml"
    path.write_text("- name: a\n- name: b\n  enabled: false\n", encoding="utf-8")

    doc = load_config_file(path, _Doc, rows_key="targets")
    assert [row.name for row in doc.targets] == ["a", "b"]
    assert doc.targets[0].enabled is True
    assert doc.targets[1].enabled is False


def test_bad_yaml(tmp_path):
    path = tmp_path / "demo.yaml"
    path.write_text("name: [unclosed\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="YAML"):
        load_config_file(path, _Demo)


def test_empty_yaml_is_rejected(tmp_path):
    path = tmp_path / "demo.yaml"
    path.write_text("# 只有注释\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="内容为空"):
        load_config_file(path, _Demo)


def test_loads_csv_rows(tmp_path):
    """CSV：表头即字段名，utf-8-sig 吃 Excel 的 BOM，开关列认 1/false，空单元格走字段默认值。"""
    path = tmp_path / "rows.csv"
    rows = [
        {"name": "a", "enabled": "1"},
        {"name": "b", "enabled": "FALSE"},
        {"name": "c", "enabled": ""},
        {"name": "", "enabled": ""},
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["name", "enabled"])
        writer.writeheader()
        writer.writerows(rows)

    doc = load_config_file(path, _Doc, rows_key="targets")
    assert [(row.name, row.enabled) for row in doc.targets] == [("a", True), ("b", False), ("c", True)]


def test_csv_row_with_extra_column_is_rejected(tmp_path):
    path = tmp_path / "rows.csv"
    path.write_text("name,enabled\na,true,extra\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="列数超过表头"):
        load_config_file(path, _Doc, rows_key="targets")


def test_csv_missing_required_field_is_rejected(tmp_path):
    path = tmp_path / "rows.csv"
    path.write_text("enabled\ntrue\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="字段校验失败"):
        load_config_file(path, _Doc, rows_key="targets")


def test_detect_format_by_suffix():
    assert detect_config_format("conf/links.json") == "json"
    assert detect_config_format("/etc/netops/conf/links.YML") == "yaml"
    assert detect_config_format("targets.CSV") == "csv"


def test_detect_format_prefers_explicit():
    assert detect_config_format("conf/links.json", "csv") == "csv"


def test_detect_format_rejects_unknown_suffix(tmp_path):
    with pytest.raises(ConfigError, match="扩展名"):
        detect_config_format(tmp_path / "links.txt")

    with pytest.raises(ConfigError, match="不支持的配置格式"):
        detect_config_format(tmp_path / "links.json", "ini")


def test_explicit_format_overrides_suffix(tmp_path):
    """扩展名不可识别时，显式 --format 仍能用（现场文件常被改名）。"""
    path = tmp_path / "links.export"
    path.write_text("name,enabled\na,1\n", encoding="utf-8")

    doc = load_config_file(path, _Doc, rows_key="targets", file_format="csv")
    assert doc.targets[0].name == "a"
