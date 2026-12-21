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

    按 ``kind`` 分组批量处理：一次 SELECT 拆新建/更新，bulk_create / bulk_update
    落库；语义与逐条版一致（同键重复后来者覆盖、已消失的配置不删资产）。
    """
    stats = SyncStats()
    groups: dict[str, list[SoftAssetDraftLike]] = {}
    for draft in drafts:
        groups.setdefault(draft.kind, []).append(draft)
    for kind, kind_drafts in groups.items():
        _apply_kind(kind, kind_drafts, stats)
    return stats


def _apply_kind(kind: str, drafts: list[SoftAssetDraftLike], stats: SyncStats) -> None:
    """一个 kind 的一批 draft：批量比对 → 分新建 / 更新 / CI 名修正三路落库。"""
    ci_type, model, key_field = _SPEC[kind]

    # 同键重复：后来者覆盖（与逐条顺序执行的最终态一致）
    by_key: dict[str, SoftAssetDraftLike] = {}
    for draft in drafts:
        by_key[draft.key] = draft

    def lookup_of(draft: SoftAssetDraftLike) -> dict:
        return draft.identity or {key_field: draft.key}

    def lookup_key(draft: SoftAssetDraftLike, fields: tuple[str, ...]) -> tuple:
        lookup = lookup_of(draft)
        return tuple(lookup[field] for field in fields)

    # 按查找键字段集合分组（域名是复合 identity，服务用单键）；一次 SELECT 取齐候选
    shapes: dict[tuple[str, ...], list[SoftAssetDraftLike]] = {}
    for draft in by_key.values():
        shapes.setdefault(tuple(lookup_of(draft).keys()), []).append(draft)
    assets: dict[tuple[tuple[str, ...], tuple], DomainAsset | LoadBalancerService] = {}
    for fields, shape_drafts in shapes.items():
        filters = {f"{field}__in": list({lookup_of(draft)[field] for draft in shape_drafts}) for field in fields}
        for asset in model.objects.filter(**filters).select_related("ci"):
            assets[(fields, tuple(getattr(asset, field) for field in fields))] = asset  # pyrefly: ignore
    now = timezone.now()

    to_create: list[SoftAssetDraftLike] = []
    to_update: list[tuple[DomainAsset | LoadBalancerService, dict]] = []
    ci_fixups: list[ConfigurationItem] = []
    for key, draft in by_key.items():
        fields = tuple(lookup_of(draft).keys())
        asset = assets.get((fields, lookup_key(draft, fields)))
        values = draft.values
        if asset is None:
            to_create.append(draft)
            continue
        # CI 名与归并键不一致时无论值是否变化都要修正（与逐条版的 CI 名修正语义一致）
        if asset.ci.name != key:
            asset.ci.name = key
            asset.ci.updated_at = now
            ci_fixups.append(asset.ci)
        if any(getattr(asset, name) != value for name, value in values.items()):
            for name, value in values.items():
                setattr(asset, name, value)
            to_update.append((asset, values))
            stats.updated += 1
        else:
            stats.unchanged += 1

    if to_create:
        keys = [draft.key for draft in to_create]
        # CI 的 ci_id / asset_kind 原本在 save() 里派生；bulk 路径按同一规则显式落值
        # （soft 大类只启用 applicant，drafts 不带 owner/applicant，两侧都落空串）
        ConfigurationItem.objects.bulk_create(
            [
                ConfigurationItem(
                    ci_id=_new_ci_id(),
                    ci_type=ci_type,
                    name=draft.key,
                    asset_kind=kind_for_ci_type(ci_type) or "",
                    created_at=now,
                    updated_at=now,
                )
                for draft in to_create
            ],
            batch_size=500,
        )
        # MySQL 的 bulk_create 不回填主键，按名字取回新建的 CI 再挂扩展表
        cis = {ci.name: ci for ci in ConfigurationItem.objects.filter(ci_type=ci_type, name__in=keys)}
        # model 是 _SPEC 的联合类型，manager 层面联合调用类型检查器不认，运行时按 kind 分发是单模型
        model.objects.bulk_create(
            [model(ci=cis[draft.key], **lookup_of(draft), **draft.values, created_at=now, updated_at=now) for draft in to_create],  # pyrefly: ignore
            batch_size=500,
        )
        stats.created += len(to_create)

    if to_update:
        update_fields: set[str] = set()
        for asset, values in to_update:
            update_fields.update(values.keys())
            asset.updated_at = now
        model.objects.bulk_update([asset for asset, _ in to_update], sorted(update_fields | {"updated_at"}), batch_size=500)  # pyrefly: ignore

    if ci_fixups:
        ConfigurationItem.objects.bulk_update(ci_fixups, ["name", "updated_at"], batch_size=500)
