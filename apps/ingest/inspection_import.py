"""巡检目标批量导入：读 JSON / YAML / CSV → 严格校验 → 写 ``ingest.InspectionTarget``。

用法见 ``manage.py import_inspection_targets``。巡检目标一行 = 一个主题下的一台主机 +
一组监控项参数，现场量几十上百条，只靠 admin 逐条点不现实，所以给一个文件入口
（与链路采集目标 ``migrate_links_to_db`` 同一套文件读取基建）。

两条与链路侧不同的口径：

- ``hostid`` / ``itemids`` 是采集侧的解析缓存，由写库任务回写，**不从文件导入**（文件里
  出现这两列直接报错），因此 ``item_param`` 必须给值——否则采集无从取数。
- 默认**增量 upsert**：只新增与更新文件里出现的行，库里多出来的行不动；``--prune`` 才按
  「文件即权威」删除（删除会连带级联清掉该目标的历史明细与日统计）。
"""

from __future__ import annotations

from pathlib import Path

from ingest.models import InspectionTarget
from netops.config import ConfigError, LooseBool, StrictModel, load_config_file

ROWS_KEY = "targets"


class InspectionImportError(ConfigError):
    """巡检目标文件缺失、不可解析或违反域规则。"""


class InspectionTargetRow(StrictModel):
    """文件里的一行巡检目标（``hostid`` / ``itemids`` 是缓存，不在字段内，出现即报错）。"""

    topic: str
    host_param: str
    item_param: str = ""
    enabled: LooseBool = True


class InspectionTargetsFile(StrictModel):
    """文件顶层结构：``{"targets": [...]}``，或裸数组（loader 的 ``rows_key`` 已包好）。"""

    targets: list[InspectionTargetRow]


def load_inspection_targets(path: str | Path, *, file_format: str | None = None) -> tuple[InspectionTargetRow, ...]:
    """读取并校验巡检目标清单；结构与域规则问题都抛 ``InspectionImportError``（消息带文件路径）。"""
    try:
        model = load_config_file(path, InspectionTargetsFile, rows_key=ROWS_KEY, file_format=file_format)
    except ConfigError as exc:
        raise InspectionImportError(str(exc)) from exc
    return _check_rows(model.targets, source=str(path))


def sync_inspection_targets(rows: tuple[InspectionTargetRow, ...], *, prune: bool = False, dry_run: bool = False) -> dict[str, int]:
    """按 ``(topic, host_param, item_param)`` 自然键同步；返回 created/updated/unchanged/pruned 计数。

    ``prune=False`` 时库里未出现在文件中的行保持不动（``pruned`` 恒为 0）；``dry_run=True``
    只统计不写库。解析缓存 ``hostid`` / ``itemids`` 不参与比较，命中行不会被清空。
    """
    existing = {(row.topic, row.host_param, row.item_param): row for row in InspectionTarget.objects.all()}
    created = updated = unchanged = 0
    for row in rows:
        key = (row.topic, row.host_param, row.item_param)
        target = existing.pop(key, None)
        if target is None:
            created += 1
            if not dry_run:
                InspectionTarget.objects.create(topic=row.topic, host_param=row.host_param, item_param=row.item_param, enabled=row.enabled)
        elif target.enabled != row.enabled:
            updated += 1
            if not dry_run:
                target.enabled = row.enabled
                target.save(update_fields=["enabled"])
        else:
            unchanged += 1

    pruned = len(existing) if prune else 0
    if prune and not dry_run:
        for target in existing.values():
            target.delete()
    return {"created": created, "updated": updated, "unchanged": unchanged, "pruned": pruned}


def _check_rows(rows: list[InspectionTargetRow], *, source: str) -> tuple[InspectionTargetRow, ...]:
    """域规则：清单非空、三个键列非空、文件内自然键不重复；顺手把首尾空白去掉。"""

    def fail(message: str) -> InspectionImportError:
        return InspectionImportError(f"{source}: {message}")

    if not rows:
        raise fail(f"{ROWS_KEY} 必须是非空数组")

    checked: list[InspectionTargetRow] = []
    seen: set[tuple[str, str, str]] = set()
    for index, row in enumerate(rows):
        topic = row.topic.strip()
        host_param = row.host_param.strip()
        item_param = row.item_param.strip()
        if not topic:
            raise fail(f"{ROWS_KEY}[{index}].topic 不能为空")
        if not host_param:
            raise fail(f"{ROWS_KEY}[{index}].host_param 不能为空")
        if not item_param:
            raise fail(f"{ROWS_KEY}[{index}].item_param 不能为空（文件导入不支持 itemids 缓存）")
        key = (topic, host_param, item_param)
        if key in seen:
            raise fail(f"{ROWS_KEY} 里 topic/host_param/item_param 重复: {'/'.join(key)}")
        seen.add(key)
        checked.append(InspectionTargetRow(topic=topic, host_param=host_param, item_param=item_param, enabled=row.enabled))
    return tuple(checked)
