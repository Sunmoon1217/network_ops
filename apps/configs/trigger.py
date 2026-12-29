"""访问流重建任务的投递触点：PolicySaver（configs）→ ``core.Task``。

configs 不 import analysis：任务类型由 analysis 在 ``ready()`` 注册，这里只按
``settings.ACCESS_FLOW_TASK_TYPE`` 调 ``core.tasks.create_task``，任务页因此能看到
每条重建记录。开关与降级语义见 handbook/analysis.md。
"""

from logging import getLogger

from django.conf import settings
from django.db import transaction

from core import config

logger = getLogger(__name__)


def request_rebuild(device_id: int, hostname: str = "", *, force: bool = False) -> None:
    """事务提交后建一条「访问流重建」任务（任务页可见；开关关闭时静默跳过）。

    ``force=True`` 时忽略投递总开关并把 ``force`` 写进任务参数，任务侧不因签名未变跳过。
    访问流只来自防火墙策略，非防火墙设备不投递（``force`` 也不投递）。
    """
    if not force and not config.get_bool("ACCESS_FLOW_DISPATCH"):
        return

    from assets.models import Device

    if not Device.objects.filter(pk=device_id, device_type="firewall").exists():
        return

    def _submit() -> None:
        from core.tasks import create_task

        try:
            if force:
                create_task(settings.ACCESS_FLOW_TASK_TYPE, params={"force": True}, target_type="device", target_id=device_id, target_label=hostname)
            else:
                create_task(settings.ACCESS_FLOW_TASK_TYPE, target_type="device", target_id=device_id, target_label=hostname)
        except Exception:
            logger.warning("投递 AccessFlow 重建任务失败（可用 manage.py rebuild access-flows 手工补）: device=%s", device_id, exc_info=True)

    transaction.on_commit(_submit)
