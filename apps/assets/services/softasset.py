"""软资产「写」这一半：候选值 → CI 台账 + 两张扩展表（只写 assets 自己的表）。

输入是 configs 侧算好的 draft；本模块不认识 configs，按 ``kind`` 查表写入。
幂等，已消失的配置不删对应资产。拆分缘由见 handbook/assets.md「归并链路」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence

from django.utils import timezone

from assets.models import CIType, ConfigurationItem, DomainAsset, LoadBalancerService
from assets.models.ci import _new_ci_id, kind_for_ci_type
from core.bulk import sync_rows


class SoftAssetDraftLike(Protocol):
    """configs 侧 draft 的结构（只用只读属性，冻结 dataclass 即可满足）。"""

    @property
    def kind(self) -> str: ...

    @property
    def key(self) -> str: ...

    @property
    def identity(self) -> dict: ...

    @property
    def values(self) -> dict: ...


#: kind → (CI 类型, 扩展表模型, 归一键字段名)
_SPEC = {
    "domain": (CIType.DOMAIN, DomainAsset, "fqdn"),
    "lb_service": (CIType.LOAD_BALANCER_SERVICE, LoadBalancerService, "asset_key"),
}


@dataclass
class SyncStats:
    """一次归并的增改统计；``skipped`` 由 configs 侧的计算阶段填入。"""

    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0

    def merge(self, other: SyncStats) -> None:
        self.created += other.created
        self.updated += other.updated
        self.unchanged += other.unchanged
        self.skipped += other.skipped

    def as_dict(self) -> dict[str, int]:
        return {"created": self.created, "updated": self.updated, "unchanged": self.unchanged, "skipped": self.skipped}


def apply_soft_assets(drafts: Sequence[SoftAssetDraftLike]) -> SyncStats:
    """把候选值写进 CI 台账与扩展表（调用方负责事务与并发锁）。

    按 ``kind`` 分组，每组走共用内核 ``core.bulk.sync_rows``（按行分片 → 读旧 →
    内存字段比对 → 只写变化列）；语义与逐条版一致（同键重复后来者覆盖、已消失的
    配置不删资产）。
    """
    stats = SyncStats()
    groups: dict[str, list[SoftAssetDraftLike]] = {}
    for draft in drafts:
        groups.setdefault(draft.kind, []).append(draft)
    for kind, kind_drafts in groups.items():
        _apply_kind(kind, kind_drafts, stats)
    return stats


def _apply_kind(kind: str, drafts: list[SoftAssetDraftLike], stats: SyncStats) -> None:
    """一个 kind 的一批 draft：按查找键形状分组交给同步内核（新建行同时建 CI）。"""
    ci_type, model, key_field = _SPEC[kind]
    now = timezone.now()

    def lookup_of(draft: SoftAssetDraftLike) -> dict:
        return draft.identity or {key_field: draft.key}

    # 按查找键字段集合分组（域名是复合 identity，服务用单键）；同键重复后来者覆盖
    shapes: dict[tuple[str, ...], dict[tuple, SoftAssetDraftLike]] = {}
    for draft in drafts:
        lookup = lookup_of(draft)
        fields = tuple(lookup.keys())
        shapes.setdefault(fields, {})[tuple(lookup[field] for field in fields)] = draft

    for fields, drafts_by_lookup in shapes.items():
        ci_fixups: list[ConfigurationItem] = []

        def convert(row: dict, instance, *, drafts_by_lookup=drafts_by_lookup, fields=fields, ci_fixups=ci_fixups) -> dict:
            """旧行 CI 名与归并键不一致时修正（值未变也要修，统一在末尾落库）。"""
            if instance is not None:
                key = drafts_by_lookup[tuple(row[field] for field in fields)].key
                if instance.ci.name != key:
                    instance.ci.name = key
                    instance.ci.updated_at = now
                    ci_fixups.append(instance.ci)
            return dict(row)

        def build_create(payloads: list[dict], *, drafts_by_lookup=drafts_by_lookup, fields=fields) -> list:
            """新行：先批量建 CI，再按名字取回（MySQL bulk_create 不回填主键）挂扩展表。"""
            keys = [drafts_by_lookup[tuple(payload[field] for field in fields)].key for payload in payloads]
            # CI 的 ci_id / asset_kind 原本在 save() 里派生；bulk 路径按同一规则显式落值
            # （soft 大类只启用 applicant，drafts 不带 owner/applicant，两侧都落空串）
            ConfigurationItem.objects.bulk_create(
                [
                    ConfigurationItem(
                        ci_id=_new_ci_id(),
                        ci_type=ci_type,
                        name=key,
                        asset_kind=kind_for_ci_type(ci_type) or "",
                        created_at=now,
                        updated_at=now,
                    )
                    for key in keys
                ],
                batch_size=500,
            )
            cis = {ci.name: ci for ci in ConfigurationItem.objects.filter(ci_type=ci_type, name__in=keys)}
            return [model(ci=cis[key], **payload, created_at=now, updated_at=now) for payload, key in zip(payloads, keys)]

        rows = [{**lookup_of(draft), **draft.values} for draft in drafts_by_lookup.values()]
        created, updated, unchanged = sync_rows(
            model,
            rows,
            key_fields=fields,
            select_related=("ci",),
            convert=convert,
            build_create=build_create,
        )
        stats.created += created
        stats.updated += updated
        stats.unchanged += unchanged
        if ci_fixups:
            ConfigurationItem.objects.bulk_update(ci_fixups, ["name", "updated_at"], batch_size=500)
