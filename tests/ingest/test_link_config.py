"""链路带宽配置（数据库权威源 + 测试夹具种子文件）的读取、校验与脱敏投影。

种子文件（``conf/links.json``）不入库、可以不存在；测试统一用随仓库的
``fixtures/links_seed.json``，管理命令的默认种子缺失行为单独测。
"""

import json
from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

from ingest.collectors.link_config import (
    LinkConfigError,
    config_path,
    load_links_config,
    parse_links_config,
)
from ingest.models import LinkTarget as LinkTargetRecord

SEED = Path(__file__).parent / "fixtures" / "links_seed.json"
CSV_SEED = Path(__file__).parent / "fixtures" / "links_seed.csv"
YAML_SEED = Path(__file__).parent / "fixtures" / "links_seed.yaml"


def _valid() -> dict:
    return {
        "targets": [
            {"scope": "ipv4", "subject": "zjbgp", "label": "中金BGP", "link_type": "internet", "host": "h1", "ifname": "eth0"},
            {"scope": "ipv4", "subject": "jxqcu", "label": "世纪互联联通", "link_type": "internet", "host": "h2", "ifname": "eth1", "enabled": False},
        ],
    }


def test_seed_fixture_is_valid():
    config = load_links_config(SEED)
    assert {target.scope for target in config.targets} == {"ipv4", "ipv6", "fwlink"}
    assert len(config.targets) == 10
    assert len(config.enabled_targets()) == 10
    assert {target.link_type for target in config.targets} == {"internet", "firewall"}
    assert {t.subject for t in config.targets if t.link_type == "firewall"} == {"coreyw", "intyw", "mgtyw", "intdmz"}


def test_meta_hides_host_and_ifname():
    config = parse_links_config(_valid())
    meta = config.meta()
    assert meta == {
        "targets": [
            {"scope": "ipv4", "subject": "zjbgp", "label": "中金BGP", "link_type": "internet", "enabled": True},
            {"scope": "ipv4", "subject": "jxqcu", "label": "世纪互联联通", "link_type": "internet", "enabled": False},
        ]
    }


def test_enabled_targets_filters_disabled():
    config = parse_links_config(_valid())
    assert [target.subject for target in config.enabled_targets()] == ["zjbgp"]


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda data: data["targets"][0].update(scope=""), "scope"),
        (lambda data: data["targets"][0].update(link_type="bad"), "link_type"),
        (lambda data: data["targets"][0].update(subject=""), "subject"),
        (lambda data: data["targets"][1].update(subject="zjbgp"), "重复"),
        (lambda data: data["targets"][0].update(label=""), "label"),
        (lambda data: data["targets"][0].update(host=""), "host"),
        (lambda data: data["targets"][0].update(ifname=""), "ifname"),
        (lambda data: data["targets"][0].update(enabled="maybe"), "enabled"),
        (lambda data: data.update(targets=[]), "非空"),
    ],
)
def test_invalid_config_is_rejected(mutate, message):
    data = _valid()
    mutate(data)
    with pytest.raises(LinkConfigError, match=message):
        parse_links_config(data)


def test_missing_file(tmp_path):
    with pytest.raises(LinkConfigError, match="不可读"):
        load_links_config(tmp_path / "missing.json")


def test_bad_json(tmp_path):
    path = tmp_path / "links.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(LinkConfigError, match="JSON"):
        load_links_config(path)


def test_config_path_resolves_relative_to_base_dir(monkeypatch):
    monkeypatch.setattr(settings, "DASHBOARD_LINKS_FILE", "conf/links.json")
    assert config_path() == Path(settings.BASE_DIR) / "conf" / "links.json"

    monkeypatch.setattr(settings, "DASHBOARD_LINKS_FILE", "/etc/netops/conf/links.json")
    assert config_path() == Path("/etc/netops/conf/links.json")


def test_seed_fixture_lists_ten_targets_with_labels():
    config = load_links_config(SEED)
    labels = {target.label for target in config.targets}
    assert {"中金BGP", "世纪互联联通", "核心业务区", "互联网DMZ"} <= labels
    assert json.dumps(config.meta(), ensure_ascii=False)


@pytest.mark.django_db
def test_db_config_matches_seed_file():
    call_command("import_seed", "links", "--file", str(SEED))
    db_config = load_links_config()
    file_config = load_links_config(SEED)

    # targets 顺序由 DB 排序决定（link_group/link_name），语义上无序，只比内容
    def as_tuples(config):
        return {(t.scope, t.subject, t.label, t.link_type, t.host, t.ifname, t.enabled) for t in config.targets}

    assert as_tuples(db_config) == as_tuples(file_config)


@pytest.mark.django_db
def test_db_empty_returns_empty_config():
    """空表 = 未初始化：返回空配置，不报错（读接口据此下发空 meta）。"""
    LinkTargetRecord.objects.all().delete()
    config = load_links_config()
    assert config.targets == ()
    assert config.meta() == {"targets": []}


@pytest.mark.django_db
def test_db_disabled_target_is_filtered():
    call_command("import_seed", "links", "--file", str(SEED))
    LinkTargetRecord.objects.filter(link_name="zjbgp").update(enabled=False)
    config = load_links_config()
    assert "zjbgp" not in [target.subject for target in config.enabled_targets()]
    meta = {target["subject"]: target["enabled"] for target in config.meta()["targets"]}
    assert meta["zjbgp"] is False


@pytest.mark.django_db
def test_migrate_command_is_idempotent():
    call_command("import_seed", "links", "--file", str(SEED))
    before = set(LinkTargetRecord.objects.values_list("link_group", "link_name", "host", "ifname"))
    call_command("import_seed", "links", "--file", str(SEED))
    after = set(LinkTargetRecord.objects.values_list("link_group", "link_name", "host", "ifname"))
    assert before == after
    assert LinkTargetRecord.objects.count() == 10


@pytest.mark.django_db
def test_default_seed_missing_is_skipped(tmp_path, monkeypatch):
    """默认种子文件不存在（不入库后的常态）：不报错，提示跳过，数据库保持不动。"""
    monkeypatch.setattr(settings, "DASHBOARD_LINKS_FILE", str(tmp_path / "missing.json"))
    out = StringIO()
    call_command("import_seed", "links", stdout=out)

    assert "种子文件不存在" in out.getvalue()
    assert "跳过" in out.getvalue()
    assert LinkTargetRecord.objects.count() == 0


@pytest.mark.django_db
def test_explicit_missing_file_raises(tmp_path):
    """显式 --file 指向不存在的文件：报 CommandError。"""
    with pytest.raises(CommandError, match="不存在"):
        call_command("import_seed", "links", "--file", tmp_path / "missing.json")


def _as_tuples(config) -> set[tuple]:
    return {(t.scope, t.subject, t.label, t.link_type, t.host, t.ifname, t.enabled) for t in config.targets}


def test_csv_seed_matches_json_seed():
    """CSV 表头即字段名，空 enabled 单元格走默认值 —— 解析结果与 JSON 种子等价。"""
    assert _as_tuples(load_links_config(CSV_SEED)) == _as_tuples(load_links_config(SEED))


def test_yaml_seed_supports_bare_list():
    """YAML 顶层裸数组由 rows_key 包成 targets，开关写真正的 bool。"""
    config = load_links_config(YAML_SEED)

    assert {target.subject for target in config.targets} == {"zjbgp", "jxqcu", "coreyw", "intdmz"}
    assert [target.enabled for target in config.targets if target.subject == "intdmz"] == [False]


def test_explicit_format_overrides_suffix(tmp_path):
    path = tmp_path / "links.export"
    path.write_text(CSV_SEED.read_text(encoding="utf-8"), encoding="utf-8")

    assert _as_tuples(load_links_config(path, file_format="csv")) == _as_tuples(load_links_config(SEED))


@pytest.mark.django_db
def test_migrate_command_accepts_csv_and_yaml():
    call_command("import_seed", "links", "--file", str(CSV_SEED))
    assert LinkTargetRecord.objects.count() == 10

    call_command("import_seed", "links", "--file", str(YAML_SEED))
    assert LinkTargetRecord.objects.count() == 4  # 全量同步语义不变：文件里没有的被删掉
