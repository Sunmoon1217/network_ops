"""工作流三阶段任务壳：采集 / 解析 / 存储（阶段式工作流，``/api/core/tasks/`` 唯一入口）。

任务体只做「取上下文 → 调 pipeline → 回写阶段状态」；业务在 ``ingest/pipeline.py``。
"""

import logging

from celery import shared_task

from core.models import Stage

from .staging import _task_device, _update_stage_status

logger = logging.getLogger(__name__)


@shared_task(bind=True, name="ingest.run_collection_stage")
def run_collection_stage(self, stage_id):
    """采集阶段 - 通过连接设备获取配置（业务在 ``pipeline.collect_device_config``）"""
    logger.info("Starting collection stage %s", stage_id)
    try:
        from ingest.pipeline import collect_device_config

        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        device = _task_device(stage.task)
        if not device:
            raise ValueError("任务无关联设备")

        config_text = collect_device_config(device)
        _update_stage_status(stage_id, "success", output_data={"config": config_text})
    except Exception as e:
        logger.exception("Collection stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        # 必须向上抛：否则 Celery 会把失败任务记为 SUCCESS，
        # 导致 AsyncResult / Flower 的失败告警与重试全部失效
        raise


@shared_task(bind=True, name="ingest.run_parsing_stage")
def run_parsing_stage(self, stage_id):
    """解析阶段 - 解析配置文本为结构化数据（业务在 ``pipeline.parse_collected_config``）"""
    logger.info("Starting parsing stage %s", stage_id)
    try:
        from ingest.pipeline import parse_collected_config

        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        task = stage.task
        device = _task_device(task)
        if device is None:
            raise ValueError("任务未关联设备，无法解析")

        collection_stage = task.stages.filter(stage_type="collection", status="success").first()
        if not collection_stage or not collection_stage.output_data:
            raise ValueError("无成功的采集阶段")

        raw_config = collection_stage.output_data.get("config", "")
        parsed_data = parse_collected_config(device, raw_config)
        if parsed_data is None:
            # 无匹配解析器：按成功收尾，原文原样传给存储阶段（空解析）
            _update_stage_status(stage_id, "success", output_data={"raw": raw_config})
            return
        _update_stage_status(stage_id, "success", output_data=parsed_data)
    except Exception as e:
        logger.exception("Parsing stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        # 同采集阶段：不抛出会让 Celery 记成 SUCCESS
        raise


@shared_task(bind=True, name="ingest.run_storage_stage")
def run_storage_stage(self, stage_id):
    """存储阶段 - 将解析结果保存到数据库（业务在 ``pipeline.persist_parsed_config``）"""
    logger.info("Starting storage stage %s", stage_id)
    try:
        from ingest.pipeline import persist_parsed_config

        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        task = stage.task
        device = _task_device(task)
        if device is None:
            raise ValueError("任务未关联设备，无法入库")

        parsing_stage = task.stages.filter(stage_type="parsing", status="success").first()
        if not parsing_stage or not parsing_stage.output_data:
            raise ValueError("无成功的解析阶段")

        total_created, total_updated = persist_parsed_config(device, parsing_stage.output_data)
        _update_stage_status(stage_id, "success", output_data={"created": total_created, "updated": total_updated})

        # 配置行已更新 → 请求刷新软资产（刷新入口合并到事务提交后执行）
        from configs.refresh import request_soft_asset_sync

        request_soft_asset_sync("存储阶段完成")
    except Exception as e:
        logger.exception("Storage stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        # 同采集/解析阶段：不抛出会让 Celery 记成 SUCCESS
        raise
