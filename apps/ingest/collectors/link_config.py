"""链路带宽配置：数据库（``ingest`` 三张链路表）为唯一权威源，文件加载仅用于种子导入 / 测试。

通用部分（路径解析 / JSON / pydantic 严格校验 / 统一异常）在 ``netops.config``；这里只保留
链路域的规则（version、scope 引用、subject 唯一、非空）与展示投影。投影 **不含
host / ifname**，所以免认证的大屏接口不会暴露现场拓扑。

``conf/links.json`` 退化为种子数据（``manage.py migrate_links_to_db`` 导入数据库），
之后在 admin 里维护；模型侧的分层约束（采集器不能反向读 analysis 的表）见 handbook/analysis.md。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from netops.config import ConfigError, StrictModel, load_json_config

CONFIG_VERSION = 1
DEFAULT_CONFIG_PATH = "conf/links.json"
PLACEHOLDER_IFNAME = "ifname"


class LinkConfigError(ConfigError):
    """链路配置缺失、不可解析或违反域规则。"""


@dataclass(frozen=True)
class LinkTarget:
    """一条链路：scope/subject 是稳定数据键，label 用于展示，host / ifname 只给采集侧。"""

    scope: str
    subject: str
    label: str
    host: str
    ifname: str
    enabled: bool = True

    def meta(self) -> dict[str, Any]:
        """脱敏投影：前端只拿 slug / 中文名 / 开关。"""
        return {"scope": self.scope, "subject": self.subject, "label": self.label, "enabled": self.enabled}


@dataclass(frozen=True)
class LinkPanel:
    """一张图：包含哪些 scope、图标题是什么。"""

    id: str
    label: str
    scopes: tuple[str, ...]

    def meta(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "scopes": list(self.scopes)}


class LinkTargetModel(StrictModel):
    """一条链路的原始配置（类型由 pydantic 严格校验，域规则在 ``_build_config``）。"""

    scope: str
    subject: str
    label: str
    host: str
    ifname: str
    enabled: bool = True


class LinkPanelModel(StrictModel):
    """一张图的原始配置。"""

    id: str
    label: str
    scopes: list[str]


class LinkConfigModel(StrictModel):
    """``conf/links.json`` 的顶层结构。"""

    version: int
    panels: list[LinkPanelModel]
    scopes: dict[str, str]
    targets: list[LinkTargetModel]


@dataclass(frozen=True)
class LinkConfig:
    panels: tuple[LinkPanel, ...]
    scopes: dict[str, str]
    targets: tuple[LinkTarget, ...]

    def enabled_targets(self) -> tuple[LinkTarget, ...]:
        return tuple(target for target in self.targets if target.enabled)

    def meta(self) -> dict[str, Any]:
        """随缓存一起下发的展示字段（不含 host / ifname）。"""
        return {
            "panels": [panel.meta() for panel in self.panels],
            "scopes": dict(self.scopes),
            "targets": [target.meta() for target in self.targets],
        }

    @classmethod
    def from_db(cls) -> "LinkConfig":
        """从数据库加载三张链路表（唯一权威源）；空表视为未初始化，直接报错。"""
        from ingest.models import LinkPanel as LinkPanelRecord
        from ingest.models import LinkScope
        from ingest.models import LinkTarget as LinkTargetRecord

        scopes = {row.group: row.label for row in LinkScope.objects.all()}
        panels = tuple(LinkPanel(id=p.panel_id, label=p.label, scopes=tuple(p.scopes)) for p in LinkPanelRecord.objects.all())
        for panel in panels:
            unknown = [scope for scope in panel.scopes if scope not in scopes]
            if unknown:
                raise LinkConfigError(f"数据库面板 {panel.id} 引用了未定义的 scope: {unknown}")
        targets = tuple(
            LinkTarget(
                scope=row.link_group,
                subject=row.link_name,
                label=row.label,
                host=row.host,
                ifname=row.ifname,
                enabled=row.enabled,
            )
            for row in LinkTargetRecord.objects.all()
        )
        if not targets:
            raise LinkConfigError("数据库无链路配置，先执行 manage.py migrate_links_to_db 导入 conf/links.json")
        return cls(panels=panels, scopes=scopes, targets=targets)


def config_path() -> Path:
    """种子文件路径：DASHBOARD_LINKS_FILE 由 settings 统一注入（env 覆盖默认值）。"""
    from django.conf import settings

    path = Path(settings.DASHBOARD_LINKS_FILE)
    return path if path.is_absolute() else settings.BASE_DIR / path


def load_links_config(path: Path | None = None) -> LinkConfig:
    """加载链路配置：默认读数据库；显式传 ``path`` 时读文件（种子导入 / 测试）。"""
    if path is not None:
        try:
            model = load_json_config(path, LinkConfigModel)
        except ConfigError as exc:
            raise LinkConfigError(str(exc)) from exc
        return _build_config(model, source=str(path))
    return LinkConfig.from_db()


def parse_links_config(data: Any, *, source: str = DEFAULT_CONFIG_PATH) -> LinkConfig:
    """校验并实例化；任何结构 / 域规则问题都带来源路径抛 ``LinkConfigError``。"""
    try:
        model = LinkConfigModel.model_validate(data)
    except ValidationError as exc:
        raise LinkConfigError(f"{source}: 字段校验失败: {exc}") from exc
    return _build_config(model, source=source)


def _build_config(model: LinkConfigModel, *, source: str) -> LinkConfig:
    """类型已由 pydantic 保证，这里只查域规则（业务语义）。"""

    def fail(message: str) -> LinkConfigError:
        return LinkConfigError(f"{source}: {message}")

    if model.version != CONFIG_VERSION:
        raise fail(f"version 必须为 {CONFIG_VERSION}（当前 {model.version!r}）")
    if not model.scopes:
        raise fail("scopes 必须是非空对象（scope slug → 中文名）")
    scopes: dict[str, str] = {}
    for scope, label in model.scopes.items():
        if not scope.strip():
            raise fail("scopes 的键不能为空")
        if not label.strip():
            raise fail(f"scopes.{scope} 的中文名不能为空")
        scopes[scope] = label.strip()

    if not model.panels:
        raise fail("panels 必须是非空数组")
    panels: list[LinkPanel] = []
    panel_ids: set[str] = set()
    for index, item in enumerate(model.panels):
        if not item.id.strip():
            raise fail(f"panels[{index}].id 不能为空")
        if item.id in panel_ids:
            raise fail(f"panels 的 id 重复: {item.id}")
        panel_ids.add(item.id)
        if not item.label.strip():
            raise fail(f"panels[{index}].label 不能为空")
        if not item.scopes:
            raise fail(f"panels[{index}].scopes 必须是非空数组")
        for scope in item.scopes:
            if scope not in scopes:
                raise fail(f"panels[{index}].scopes 引用了未定义的 scope: {scope!r}")
        panels.append(LinkPanel(id=item.id, label=item.label.strip(), scopes=tuple(item.scopes)))

    if not model.targets:
        raise fail("targets 必须是非空数组")
    targets: list[LinkTarget] = []
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(model.targets):
        if item.scope not in scopes:
            raise fail(f"targets[{index}].scope 未在 scopes 中定义: {item.scope!r}")
        if not item.subject.strip():
            raise fail(f"targets[{index}].subject 不能为空")
        key = (item.scope, item.subject.strip())
        if key in seen:
            raise fail(f"targets 里 scope/subject 重复: {item.scope}/{item.subject}")
        seen.add(key)
        if not item.label.strip():
            raise fail(f"targets[{index}].label 不能为空")
        if not item.host.strip():
            raise fail(f"targets[{index}].host 不能为空")
        if not item.ifname.strip():
            raise fail(f"targets[{index}].ifname 不能为空")
        targets.append(
            LinkTarget(
                scope=item.scope,
                subject=item.subject.strip(),
                label=item.label.strip(),
                host=item.host.strip(),
                ifname=item.ifname.strip(),
                enabled=item.enabled,
            )
        )

    return LinkConfig(panels=tuple(panels), scopes=scopes, targets=tuple(targets))
