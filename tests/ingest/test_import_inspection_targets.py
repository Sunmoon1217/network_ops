"""巡检目标批量导入（``ingest.inspection_import`` + ``import_seed inspection`` 命令）。

夹具 ``fixtures/inspection_targets_seed.csv`` 是 4 条目标（一条 enabled 空 = 默认启用、
一条 enabled=false）；JSON / YAML 变体在测试里现写，验证三种格式走同一条校验与同步。
"""

import json
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from ingest.inspection_import import InspectionImportError, load_inspection_targets, sync_inspection_targets
from ingest.models import InspectionMetricDaily, InspectionSample, InspectionTarget

SEED = Path(__file__).parent / "fixtures" / "inspection_targets_seed.csv"

ROWS = [
    {"topic": "设备CPU", "host_param": "SW-CORE-01", "item_param": "cpu utilization"},
    {"topic": "设备内存", "host_param": "FW-COREYW-01", "item_param": "vm.memory.size[pavailable]", "enabled": False},
]


def _tuples(rows) -> set[tuple[str, str, str, bool]]:
    return {(row.topic, row.host_param, row.item_param, row.enabled) for row in rows}


def _db_tuples() -> set[tuple[str, str, str, bool]]:
    return _tuples(InspectionTarget.objects.all())


def test_seed_fixture_is_valid():
    rows = load_inspection_targets(SEED)

    assert len(rows) == 4
    assert rows[0].topic == "设备CPU" and rows[0].host_param == "SW-CORE-01"
    assert rows[0].enabled is True  # 空单元格走字段默认值（启用）
    assert {row.enabled for row in rows} == {True, False}


def test_json_and_yaml_match_csv_rows(tmp_path):
    """三种格式解析出同一批目标：JSON 用 {"targets": [...]}，YAML 用裸数组。"""
    csv_rows = load_inspection_targets(SEED)
    json_path = tmp_path / "targets.json"
    payload = {"targets": [{"topic": row.topic, "host_param": row.host_param, "item_param": row.item_param, "enabled": row.enabled} for row in csv_rows]}
    json_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    yaml_path = tmp_path / "targets.yaml"
    body = "".join(f'- topic: {row.topic}\n  host_param: {row.host_param}\n  item_param: "{row.item_param}"\n  enabled: {str(row.enabled).lower()}\n' for row in csv_rows)
    yaml_path.write_text(body, encoding="utf-8")

    assert _tuples(load_inspection_targets(json_path)) == _tuples(csv_rows)
    assert _tuples(load_inspection_targets(yaml_path)) == _tuples(csv_rows)


def test_trims_whitespace_and_rejects_duplicates(tmp_path):
    path = tmp_path / "targets.csv"
    path.write_text("topic,host_param,item_param\n 设备CPU , SW-1 , cpu \n设备CPU,SW-1,cpu\n", encoding="utf-8")

    with pytest.raises(InspectionImportError, match="重复"):
        load_inspection_targets(path)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("topic,host_param,item_param\n", "非空数组"),
        ("topic,host_param,item_param\n,SW-1,cpu\n", "topic"),
        ("topic,host_param,item_param\n设备CPU,,cpu\n", "host_param"),
        ("topic,host_param,item_param\n设备CPU,SW-1,\n", "item_param"),
        ("topic,host_param,item_param,hostid\n设备CPU,SW-1,cpu,10101\n", "hostid"),
        ("topic,host_param,item_param,note\n设备CPU,SW-1,cpu,x\n", "note"),
    ],
)
def test_invalid_files_are_rejected(tmp_path, content, message):
    """域规则与未知列都要报错：hostid / itemids 是采集侧缓存，不接受从文件导入。"""
    path = tmp_path / "targets.csv"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(InspectionImportError, match=message):
        load_inspection_targets(path)


@pytest.mark.django_db
def test_command_imports_csv_and_is_idempotent():
    out = StringIO()
    call_command("import_seed", "inspection", "--file", str(SEED), stdout=out)

    assert InspectionTarget.objects.count() == 4
    assert "新增 4" in out.getvalue()

    call_command("import_seed", "inspection", "--file", str(SEED), stdout=out)
    assert InspectionTarget.objects.count() == 4
    assert "新增 0" in out.getvalue() and "未变 4" in out.getvalue()


@pytest.mark.django_db
def test_command_imports_json(tmp_path):
    path = tmp_path / "targets.json"
    path.write_text(json.dumps({"targets": ROWS}, ensure_ascii=False), encoding="utf-8")
    call_command("import_seed", "inspection", "--file", str(path))

    assert _db_tuples() == {("设备CPU", "SW-CORE-01", "cpu utilization", True), ("设备内存", "FW-COREYW-01", "vm.memory.size[pavailable]", False)}


@pytest.mark.django_db
def test_command_keeps_extra_rows_without_prune():
    """默认增量：库里多出来的行（admin 手工加的）保持不动。"""
    call_command("import_seed", "inspection", "--file", str(SEED))
    InspectionTarget.objects.create(topic="手工加的", host_param="SW-9", item_param="cpu")

    call_command("import_seed", "inspection", "--file", str(SEED))
    assert InspectionTarget.objects.filter(topic="手工加的").exists()


@pytest.mark.django_db
def test_command_prune_removes_extra_rows_and_their_history():
    call_command("import_seed", "inspection", "--file", str(SEED))
    stale = InspectionTarget.objects.create(topic="手工加的", host_param="SW-9", item_param="cpu")
    InspectionSample.objects.create(target=stale, date="2026-12-01", itemid="1", clock=1_700_000_000, value=1.0)
    InspectionMetricDaily.objects.create(target=stale, date="2026-12-01", avg=1.0)

    out = StringIO()
    call_command("import_seed", "inspection", "--file", str(SEED), "--prune", stdout=out)

    assert not InspectionTarget.objects.filter(topic="手工加的").exists()
    assert "删除 1" in out.getvalue()
    assert not InspectionSample.objects.exists() and not InspectionMetricDaily.objects.exists()


@pytest.mark.django_db
def test_dry_run_validates_without_writing():
    out = StringIO()
    call_command("import_seed", "inspection", "--file", str(SEED), "--dry-run", stdout=out)

    assert InspectionTarget.objects.count() == 0
    assert "[dry-run]" in out.getvalue() and "新增 4" in out.getvalue()


@pytest.mark.django_db
def test_sync_keeps_cached_ids_on_matched_rows():
    """命中行只改开关：解析缓存 hostid / itemids 不会被导入清空。"""
    InspectionTarget.objects.create(topic="设备CPU", host_param="SW-CORE-01", item_param="cpu utilization", hostid="10101", itemids=["42"])

    stats = sync_inspection_targets(load_inspection_targets(SEED))
    target = InspectionTarget.objects.get(host_param="SW-CORE-01")

    assert (stats["created"], stats["updated"], stats["unchanged"]) == (3, 0, 1)
    assert target.hostid == "10101" and target.itemids == ["42"]


@pytest.mark.django_db
def test_sync_updates_changed_rows():
    InspectionTarget.objects.create(topic="设备CPU", host_param="SW-CORE-01", item_param="cpu utilization", enabled=False)

    stats = sync_inspection_targets(load_inspection_targets(SEED))

    assert (stats["created"], stats["updated"], stats["unchanged"]) == (3, 1, 0)
    assert ("设备CPU", "SW-CORE-01", "cpu utilization", True) in _db_tuples()


@pytest.mark.django_db
def test_command_missing_file_raises(tmp_path):
    with pytest.raises(CommandError, match="不存在"):
        call_command("import_seed", "inspection", "--file", str(tmp_path / "missing.csv"))


@pytest.mark.django_db
def test_default_seed_missing_skips(tmp_path, settings):
    """缺省 --file 走 INSPECTION_SEED_FILE；默认文件缺失时跳过不报错（目标以库为准）。"""
    settings.INSPECTION_SEED_FILE = str(tmp_path / "missing.csv")
    out = StringIO()
    call_command("import_seed", "inspection", stdout=out)

    assert "跳过" in out.getvalue()
    assert not InspectionTarget.objects.exists()


@pytest.mark.django_db
def test_default_seed_path_imports(tmp_path, settings):
    """缺省 --file 时从 INSPECTION_SEED_FILE 指向的文件导入。"""
    seed = tmp_path / "inspection.csv"
    seed.write_bytes(SEED.read_bytes())
    settings.INSPECTION_SEED_FILE = str(seed)

    call_command("import_seed", "inspection")

    assert InspectionTarget.objects.count() == 4


@pytest.mark.django_db
def test_command_rejects_unknown_suffix(tmp_path):
    path = tmp_path / "targets.txt"
    path.write_text("topic,host_param,item_param\n设备CPU,SW-1,cpu\n", encoding="utf-8")

    with pytest.raises(CommandError, match="扩展名"):
        call_command("import_seed", "inspection", "--file", str(path))

    call_command("import_seed", "inspection", "--file", str(path), "--format", "csv")
    assert InspectionTarget.objects.count() == 1
