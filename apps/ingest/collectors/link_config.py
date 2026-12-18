"""链路带宽配置：数据库（``ingest`` 链路采集目标表）为唯一权威源，文件加载仅用于种子导入 / 测试。

通用部分（路径解析 / JSON·YAML·CSV / pydantic 严格校验 / 统一异常）在 ``netops.config``；这里只保留
链路域的规则（link_type 合法、subject 唯一、非空）与展示投影。面板与 scope 分组由前端每张图
自行声明，后端不存；投影 **不含 host / ifname**，所以免认证的大屏接口不会暴露现场拓扑。

种子文件（默认 ``conf/links.json``）**不入库、可以不存在**：``manage.py migrate_links_to_db``
导入数据库后 admin 维护，默认种子缺失时命令跳过并提示（显式 ``--file`` 缺失才报错）；模型侧的分层约束（采集器不能反向读 analysis 的表）见 handbook/analysis.md。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from netops.config import ConfigError, LooseBool, StrictModel, load_config_file

DEFAULT_CONFIG_PATH = "conf/links.json"
PLACEHOLDER_IFNAME = "ifname"


class LinkConfigError(ConfigError):
    """链路配置缺失、不可解析或违反域规则。"""


@dataclass(frozen=True)
class LinkTarget:
    """一条链路：scope/subject 是稳定数据键，link_type 给总览卡片分类，host / ifname 只给采集侧。"""

    scope: str
    subject: str
    label: str
    link_type: str
    host: str
    ifname: str
    enabled: bool = True

    def meta(self) -> dict[str, Any]:
        """脱敏投影：前端只拿 scope / subject / 中文名 / 类型 / 开关。"""
        return {
            "scope": self.scope,
            "subject": self.subject,
            "label": self.label,
            "link_type": self.link_type,
            "enabled": self.enabled,
        }


class LinkTargetModel(StrictModel):
    """一条链路的原始配置（类型由 pydantic 严格校验，域规则在 ``_build_config``）。"""

    scope: str
    subject: str
    label: str
    link_type: str
    host: str
    ifname: str
    enabled: LooseBool = True


class LinkConfigModel(StrictModel):
    """``conf/links.json`` 的顶层结构：只有采集目标清单。"""

    targets: list[LinkTargetModel]


@dataclass(frozen=True)
class LinkConfig:
    targets: tuple[LinkTarget, ...]

    def enabled_targets(self) -> tuple[LinkTarget, ...]:
        return tuple(target for target in self.targets if target.enabled)

    def meta(self) -> dict[str, Any]:
        """随缓存一起下发的展示字段（不含 host / ifname）。"""
        return {"targets": [target.meta() for target in self.targets]}

    @classmethod
    def from_db(cls) -> "LinkConfig":
        """从数据库加载链路采集目标表（唯一权威源）；空表视为未初始化，返回空配置（读接口拿到空 meta 画空图框）。"""
        from ingest.models import LinkTarget as LinkTargetRecord

        targets = tuple(
            LinkTarget(
                scope=row.link_group,
                subject=row.link_name,
                label=row.label,
                link_type=row.link_type,
                host=row.host,
                ifname=row.ifname,
                enabled=row.enabled,
            )
            for row in LinkTargetRecord.objects.all()
        )
        return cls(targets=targets)


def config_path() -> Path:
    """种子文件路径：DASHBOARD_LINKS_FILE 由 settings 统一注入（env 覆盖默认值）。"""
    from django.conf import settings

    path = Path(settings.DASHBOARD_LINKS_FILE)
    return path if path.is_absolute() else settings.BASE_DIR / path


def load_links_config(path: Path | None = None, *, file_format: str | None = None) -> LinkConfig:
    """加载链路配置：默认读数据库；显式传 ``path`` 时读文件（种子导入 / 测试，JSON/YAML/CSV）。"""
    if path is not None:
        try:
            model = load_config_file(path, LinkConfigModel, rows_key="targets", file_format=file_format)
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
    from ingest.models import LinkType

    def fail(message: str) -> LinkConfigError:
        return LinkConfigError(f"{source}: {message}")

    if not model.targets:
        raise fail("targets 必须是非空数组")
    targets: list[LinkTarget] = []
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(model.targets):
        if not item.scope.strip():
            raise fail(f"targets[{index}].scope 不能为空")
        if not item.subject.strip():
            raise fail(f"targets[{index}].subject 不能为空")
        key = (item.scope.strip(), item.subject.strip())
        if key in seen:
            raise fail(f"targets 里 scope/subject 重复: {item.scope}/{item.subject}")
        seen.add(key)
        if not item.label.strip():
            raise fail(f"targets[{index}].label 不能为空")
        link_type = item.link_type.strip()
        if link_type not in LinkType.values:
            raise fail(f"targets[{index}].link_type 必须是 {'/'.join(LinkType.values)} 之一: {item.link_type!r}")
        if not item.host.strip():
            raise fail(f"targets[{index}].host 不能为空")
        if not item.ifname.strip():
            raise fail(f"targets[{index}].ifname 不能为空")
        targets.append(
            LinkTarget(
                scope=item.scope.strip(),
                subject=item.subject.strip(),
                label=item.label.strip(),
                link_type=link_type,
                host=item.host.strip(),
                ifname=item.ifname.strip(),
                enabled=item.enabled,
            )
        )

    return LinkConfig(targets=tuple(targets))
