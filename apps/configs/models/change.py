"""配置变更记录：老设备增量入库时的行级差异日志。"""

from typing import TYPE_CHECKING

from django.db import models


class ConfigChange(models.Model):
    """一条配置行的增量变更（新增 / 字段更新）。

    只由配置保存链在老设备的差异更新里写入；新设备首次录入与 ``reparse``
    全量重建不落此表。字段级差异格式 ``{field: {"old": ..., "new": ...}}``。
    """

    ACTION_CREATE = "create"
    ACTION_UPDATE = "update"
    ACTION_DELETE = "delete"
    ACTION_CHOICES = (
        (ACTION_CREATE, "新增"),
        (ACTION_UPDATE, "更新"),
        (ACTION_DELETE, "删除"),
    )

    device = models.ForeignKey("assets.Device", on_delete=models.CASCADE, related_name="config_changes", verbose_name="关联设备")
    model = models.CharField(max_length=64, verbose_name="配置模型")
    object_key = models.CharField(max_length=255, verbose_name="对象键")
    action = models.CharField(max_length=16, choices=ACTION_CHOICES, verbose_name="动作")
    changes = models.JSONField(default=dict, blank=True, verbose_name="字段变更")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="变更时间")

    if TYPE_CHECKING:
        device_id: int

    class Meta:
        verbose_name = "配置变更"
        verbose_name_plural = verbose_name
        ordering = ("-created_at", "-pk")
        indexes = (models.Index(fields=["device", "created_at"], name="idx_config_change_device_time"),)

    def __str__(self):
        return f"{self.device_id} {self.model} {self.object_key} {self.action}"
