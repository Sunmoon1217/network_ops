from django.apps import AppConfig


def resolve_device_label(device_id: int) -> str | None:
    """把设备主键解析成 hostname；设备不存在返回 ``None``。

    由 core 的任务词汇注册表调用（``Task`` 用 ``target_type`` / ``target_id`` 软引用
    设备，core 自己不查 assets 的表）。
    """
    from assets.models import Device

    return Device.objects.filter(pk=device_id).values_list("hostname", flat=True).first()


class AssetsConfig(AppConfig):
    name = "assets"
    verbose_name = "资产管理"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        # 设备 CI 登记信号（admin / API / ORM 全入口兜底）；软资产刷新入口在
        # configs.refresh（assets 不认识 configs），本域除此之外不注册其它接收器
        from . import signals  # noqa: F401 —— 引入即注册信号接收器

        self._register_task_target()

    def _register_task_target(self):
        """把「设备」登记成任务的作用目标类型。

        ``feeds_device_fields=True``：Task 的历史字段 device / device_hostname 由本类型填。
        """
        from core.tasktypes import register_target_type

        register_target_type("device", "设备", resolve_device_label, feeds_device_fields=True)
