"""资产域信号：设备保存后自动登记进 CI 主表（存量登记的机制化兜底）。

``ensure_ci_for_device`` 幂等（已有映射只同步 name），admin / API / ORM / Excel 导入
全入口都经 ``Device.save()`` 触发，新创建点不需要显式调用。边界：``bulk_create`` /
``bulk_update`` 不发信号（``register_assets`` 命令是对账兜底）；``raw=True``（loaddata
/ fixtures）跳过。
"""

from django.db.models.signals import post_save
from django.dispatch import receiver

from assets.models import Device
from assets.services.access import ensure_ci_for_device


@receiver(post_save, sender=Device, dispatch_uid="device_register_ci")
def register_device_ci(sender, instance, created, raw, **kwargs):
    """Device 保存后同步登记 CI 统一台账（raw 加载时跳过，避免迁移误触）。"""
    if raw:
        return
    ensure_ci_for_device(instance)
