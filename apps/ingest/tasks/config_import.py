"""导入配置两阶段任务壳：``config_parse`` 读 Git 解析落中间产物 → ``config_storage`` 分发 Saver。

业务在 ``ingest/pipeline.py``（``parse_device_config`` / ``apply_device_config``）。
"""

import logging

from celery import shared_task

from core.models import Stage

from .staging import _update_stage_status

logger = logging.getLogger(__name__)


def _config_from_stage(stage):
    """取阶段对应的 ``DeviceConfig``（缺失 ``config_id`` 视为阶段失败）。"""
    config_id = (stage.task.params or {}).get("config_id")
    if not config_id:
        raise ValueError("任务参数缺少 config_id")

    from configs.models import DeviceConfig

    return DeviceConfig.objects.select_related("device").filter(pk=config_id).first(), config_id


@shared_task(bind=True, name="ingest.run_config_parse_stage")
def run_config_parse_stage(self, stage_id):
    """导入配置·解析阶段：读 Git → 解析 → 写回 ``config_json``（中间产物落库）。

    跳过（堆叠备机 / Git 无配置 / 无解析器）记 success + ``output_data.skipped``：
    推进逻辑见 ``advance_stage``，会把整个任务按成功收尾、不再投递入库阶段。
    """
    logger.info("Starting config parse stage %s", stage_id)
    try:
        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        config, config_id = _config_from_stage(stage)
        if config is None:
            # 设备被删会连同快照一起 CASCADE：目标已不存在，按「无事可做」收尾
            _update_stage_status(stage_id, "success", output_data={"skipped": "配置或设备已删除"})
            logger.info("DeviceConfig %s 已不存在，跳过", config_id)
            return

        from ingest.pipeline import parse_device_config

        result = parse_device_config(config.device, config)
        _update_stage_status(stage_id, "success", output_data={"parsed": result.parsed, "skipped": result.skipped})
    except Exception as e:
        logger.exception("Config parse stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        # 同采集/解析/存储阶段：不抛出会让 Celery 记成 SUCCESS
        raise


@shared_task(bind=True, name="ingest.run_config_storage_stage")
def run_config_storage_stage(self, stage_id):
    """导入配置·入库阶段：读已落库的 ``config_json`` → 分发 Saver 写库。"""
    logger.info("Starting config storage stage %s", stage_id)
    try:
        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        config, config_id = _config_from_stage(stage)
        if config is None:
            _update_stage_status(stage_id, "success", output_data={"skipped": "配置或设备已删除"})
            logger.info("DeviceConfig %s 已不存在，跳过", config_id)
            return

        from ingest.pipeline import apply_device_config

        result = apply_device_config(config.device, config)
        output_data = {
            "created": result.created,
            "updated": result.updated,
            "skipped": result.skipped,
            "outcomes": [{"keys": outcome.keys, "created": outcome.created, "updated": outcome.updated} for outcome in result.outcomes],
        }

        # 配置行可能被 Saver 改过 → 请求刷新域名 / 负载均衡资产（事务提交后执行）
        if result.outcomes:
            from configs.refresh import request_soft_asset_sync

            request_soft_asset_sync(f"导入配置入库完成: DeviceConfig {config_id}")

        if result.errors:
            # 部分 Saver 失败：数据可能已部分入库，阶段判失败让人看见
            detail = "；".join(f"{outcome.label}: {outcome.error}" for outcome in result.errors)
            _update_stage_status(stage_id, "failed", output_data=output_data, error_message=detail)
            raise RuntimeError(f"配置入库部分失败: {detail}")

        _update_stage_status(stage_id, "success", output_data=output_data)
    except Exception as e:
        # 同采集/解析/存储阶段：不抛出会让 Celery 记成 SUCCESS
        logger.exception("Config storage stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        raise
