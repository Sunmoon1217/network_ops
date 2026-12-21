"""任务壳共用的阶段推进与上下文工具（各任务子模块 import）。"""

import logging

from core.tasks import update_stage_status

logger = logging.getLogger(__name__)

# 阶段推进表（storage / inspection_write 是各自链的最后一个阶段）
_NEXT_STAGE = {
    "collection": "parsing",
    "parsing": "storage",
    "config_parse": "config_storage",
    "inspection_collect": "inspection_write",
}


def _update_stage_status(stage_id, status, output_data=None, error_message=""):
    """更新阶段状态并把本链的阶段映射交给 core 推进。"""
    update_stage_status(stage_id, status, output_data=output_data, error_message=error_message, next_stages=_NEXT_STAGE)


def _task_device(task):
    """按软引用取任务的作用设备：类型不是设备、或设备已被删 → ``None``。"""
    from assets.models import Device

    if task.target_type != "device" or not task.target_id:
        return None
    return Device.objects.filter(pk=task.target_id).first()
