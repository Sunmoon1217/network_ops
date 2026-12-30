"""配置处理流水线：读 Git → 解析 → 分发 Saver。

后台新建快照、批量导入阶段与管理命令 ``reparse`` 共用这一份逻辑：
重跑不必伪造 ``created`` 标志，失败原因也能作为返回值带出来（调用方自己决定报错方式）。
为什么单独成文件：见 handbook/ingest.md
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class SaverOutcome:
    """单个 Saver 的执行结果"""

    keys: list[str]
    created: int = 0
    updated: int = 0
    error: str = ""

    @property
    def label(self) -> str:
        return ",".join(self.keys)


@dataclass
class PipelineResult:
    """一次流水线的整体结果"""

    parsed: bool = False
    config_json: dict[str, Any] = field(default_factory=dict)
    outcomes: list[SaverOutcome] = field(default_factory=list)
    # 未执行的原因（堆叠备机 / Git 无配置 / 无匹配解析器）
    skipped: str = ""

    @property
    def errors(self) -> list[SaverOutcome]:
        return [outcome for outcome in self.outcomes if outcome.error]

    @property
    def created(self) -> int:
        return sum(outcome.created for outcome in self.outcomes)

    @property
    def updated(self) -> int:
        return sum(outcome.updated for outcome in self.outcomes)


def parse_device_config(device, device_config, *, force_parse: bool = False) -> PipelineResult:
    """解析阶段：读 Git → 解析 → 写回 ``config_json``（中间产物落库），不碰 Saver。

    ``force_parse=True`` 时忽略已有的 ``config_json`` 重新解析（改了 TTP 模板、
    或补上设备的厂商/型号之后需要），否则只在 ``config_json`` 为空时解析。
    堆叠组备机的配置归属主设备，这类设备直接跳过并写进 ``result.skipped``。
    """
    result = PipelineResult()

    from configs.config_owner import resolve_config_owner

    owner = resolve_config_owner(device)
    if owner.pk != device.pk:
        result.skipped = f"堆叠备机，配置归属 {owner.hostname}"
        logger.warning("设备 %s 跳过解析：%s", device.hostname, result.skipped)
        return result

    config_json = device_config.config_json if isinstance(device_config.config_json, dict) else {}
    if force_parse or not config_json:
        config_json = _parse_config(device, device_config, result)
        if not config_json:
            return result

    result.config_json = config_json
    return result


def apply_device_config(device, device_config, *, record_changes: bool | None = None) -> PipelineResult:
    """入库阶段：读已落库的 ``config_json`` → 分发 Saver 写库（不再读 Git / 解析）。

    ``record_changes``：是否写 ``ConfigChange``；缺省按「设备是否已有配置行」判定
    （新设备首次录入不记，老设备差异更新记）。
    """
    result = PipelineResult()

    from configs.config_owner import resolve_config_owner

    owner = resolve_config_owner(device)
    if owner.pk != device.pk:
        result.skipped = f"堆叠备机，配置归属 {owner.hostname}"
        logger.warning("设备 %s 跳过入库：%s", device.hostname, result.skipped)
        return result

    config_json = device_config.config_json if isinstance(device_config.config_json, dict) else {}
    if not config_json:
        result.skipped = "无解析结果（config_json 为空）"
        logger.warning("DeviceConfig %s: %s", device_config.pk, result.skipped)
        return result

    result.config_json = config_json
    _dispatch_savers(device, config_json, result, record_changes=record_changes)
    # 一行摘要：同步路径与阶段任务都靠它判断「这条配置到底干了什么」
    logger.info(
        "设备 %s 流水线完成: 解析=%s 新建=%d 更新=%d 失败=%d",
        device.hostname,
        result.parsed,
        result.created,
        result.updated,
        len(result.errors),
    )
    return result


def run_config_pipeline(device, device_config, *, force_parse: bool = False, record_changes: bool = False) -> PipelineResult:
    """同步编排「解析 → 入库」（管理命令 ``reparse`` / 脚本用）。

    异步链路按中间产物落库点拆成两个阶段：``config_parse`` 写 ``config_json``，
    ``config_storage`` 再读它分发给 Saver；这里只是把两段顺序调一遍。
    ``record_changes`` 缺省 ``False``：``reparse`` 属于全量重建，不落配置变更表。
    """
    parsed = parse_device_config(device, device_config, force_parse=force_parse)
    if parsed.skipped:
        return parsed
    applied = apply_device_config(device, device_config, record_changes=record_changes)
    applied.parsed = parsed.parsed
    return applied


def _parse_config(device, device_config, result: PipelineResult) -> dict:
    """从 Git 取配置原文并解析，成功后写回 config_json"""
    from core.repo import get_config

    commit_hash = device_config.git_commit_hash
    raw_text = get_config(device.hostname, commit_hash)
    if not raw_text:
        short = commit_hash[:8] if commit_hash else "None"
        result.skipped = f"Git 无配置 (hash={short})"
        logger.warning("DeviceConfig %s: %s", device_config.pk, result.skipped)
        return {}

    from configs.parsers.factory import ParserFactory

    try:
        parser = ParserFactory.get_parser(device)
    except ValueError as e:
        result.skipped = f"无匹配解析器: {e}"
        logger.warning("设备 %s %s", device.hostname, result.skipped)
        return {}

    start = time.time()
    config_json = parser.parse(raw_text)
    duration = time.time() - start
    if not isinstance(config_json, dict):
        config_json = {}
    device_config.config_json = config_json
    device_config.parse_duration = round(duration, 3)
    device_config.save(update_fields=["config_json", "parse_duration", "updated_at"])
    result.parsed = True
    logger.info("设备 %s 配置解析完成 (%.3fs)", device.hostname, duration)
    return config_json


def finalize_config_save(device) -> None:
    """配置保存收尾：同步当前策略签名快照，再请求访问流重建（事务提交后建任务）。

    签名按模型整体重算（地址簿/服务变化也能传导到引用策略），worker 只读这份快照做增量 diff。
    """
    from configs.signature import sync_policy_signatures
    from configs.trigger import request_rebuild

    try:
        sync_policy_signatures(device)
    except Exception:
        logger.exception("设备 %s 策略签名同步失败", device.hostname)
    request_rebuild(device.pk, device.hostname)


def _dispatch_savers(device, config_json: dict, result: PipelineResult, *, record_changes: bool | None = None) -> None:
    """按顶层 key 找到 Saver 并逐个执行；单个失败只记录，不中断其余"""
    from configs.changelog import is_first_ingest, record_config_changes
    from configs.savers.registry import build_saver_payloads

    payloads = build_saver_payloads(device.device_type, config_json)
    if not payloads:
        return
    enabled = (not is_first_ingest(device)) if record_changes is None else record_changes
    with record_config_changes(enabled):
        for saver, payload in payloads:
            outcome = SaverOutcome(keys=list(payload))
            try:
                outcome.created, outcome.updated = saver.save(device, payload)
                logger.info("设备 %s [%s] 保存完成: +%d ~%d", device.hostname, outcome.label, outcome.created, outcome.updated)
            except Exception as e:
                outcome.error = str(e)
                logger.error("设备 %s [%s] 保存失败: %s", device.hostname, outcome.label, e, exc_info=True)
            result.outcomes.append(outcome)
    finalize_config_save(device)


# 工作流三阶段（collection / parsing / storage）的业务步骤：阶段任务壳（ingest.tasks）调用，
# 与导入配置链的 parse_device_config / apply_device_config 同层。


def collect_device_config(device) -> str:
    """采集阶段：解析配置属主 → 取属主的 SSH 接入 → 连接取配置原文。

    Args:
        device: 目标设备（堆叠备机会解析到主设备）。

    Returns:
        配置原文文本。

    Raises:
        ValueError: 设备无可用 SSH 接入信息。
    """
    from assets.services.access import get_enabled_access, to_connector_kwargs
    from configs.config_owner import resolve_config_owner

    access = get_enabled_access(resolve_config_owner(device), "ssh")
    if access is None:
        raise ValueError(f"设备 {device.hostname} 无可用接入信息")

    # TODO: 调用实际采集器（napalm/netmiko），目前是占位结果
    connector = to_connector_kwargs(access)
    logger.info("采集 %s → %s:%s", device.hostname, connector["host"], connector["port"])
    return f"# placeholder config for {device.hostname}"


def parse_collected_config(device, raw_config: str) -> dict | None:
    """解析阶段：按设备匹配解析器解析配置原文。

    Returns:
        解析结果 dict；设备无匹配解析器时 ``None``（调用方按 skipped 收尾）。
    """
    from configs.parsers.factory import ParserFactory

    try:
        parser = ParserFactory.get_parser(device)
    except ValueError:
        logger.warning("设备 %s 无匹配解析器，跳过解析", device.hostname)
        return None
    return parser.parse(raw_config)


def persist_parsed_config(device, parsed_data: dict, *, record_changes: bool | None = None) -> tuple[int, int]:
    """存储阶段：按设备类型分发 Saver 写库（单个 Saver 失败直接上抛，让阶段整体判失败）。

    与导入配置链不同，本链不做逐 Saver 容错。``record_changes`` 缺省按是否
    新设备首次录入判定，口径同 ``apply_device_config``。

    Returns:
        ``(created, updated)`` 合计行数。
    """
    from configs.changelog import is_first_ingest, record_config_changes
    from configs.savers.registry import build_saver_payloads

    payloads = build_saver_payloads(device.device_type, parsed_data)
    if not payloads:
        return (0, 0)
    enabled = (not is_first_ingest(device)) if record_changes is None else record_changes
    total_created, total_updated = 0, 0
    with record_config_changes(enabled):
        for saver, payload in payloads:
            created, updated = saver.save(device, payload)
            total_created += created
            total_updated += updated
    finalize_config_save(device)
    return total_created, total_updated
