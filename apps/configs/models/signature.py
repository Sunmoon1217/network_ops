"""配置行当前签名快照：Saver 写入最新内容签名，访问流 worker 只读做增量对比。"""

from typing import TYPE_CHECKING

from django.db import models


class ConfigSignature(models.Model):
    """配置对象的当前内容签名（每设备每类对象一行）。

    ``hash`` 由 ``configs.signature`` 按配置内容归一计算，Saver 落库后同步更新；
    访问流侧用它和 ``AccessFlowPolicy.signature``（已应用签名）比较决定是否重建。
    ``kind`` 预留扩展（address_book / service / 后续 GTM/LTM），当前写 ``policy``。
    """

    KIND_CHOICES = (
        ("policy", "安全策略"),
        ("address_book", "地址簿"),
        ("service", "服务"),
    )

    device = models.ForeignKey("assets.Device", on_delete=models.CASCADE, verbose_name="关联设备")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default="policy", verbose_name="对象类型")
    object_pk = models.PositiveBigIntegerField(verbose_name="配置对象主键")
    hash = models.CharField(max_length=32, verbose_name="内容签名")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    if TYPE_CHECKING:
        device_id: int

    class Meta:
        verbose_name = "配置行签名"
        verbose_name_plural = verbose_name
        constraints = (
            models.UniqueConstraint(
                fields=("device", "kind", "object_pk"),
                name="uni_config_signature",
            ),
        )
        indexes = (models.Index(fields=["device", "kind"], name="idx_config_sig_device_kind"),)

    def __str__(self):
        return f"{self.device_id}:{self.kind}:{self.object_pk}"
