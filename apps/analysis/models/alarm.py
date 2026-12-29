"""告警接收模型：阿里云 SLS / 云监控（SLB 等）推送的告警原始记录。

推送经 ``/api/analysis/alarms/webhook/<source>/`` 入库：报文整体存 ``payload``，
归一字段（subject / severity / target / occurred_at）只做最小提取。富化与转发
（外部连接 ``alarm_push``）是后续需求，当前不实现。本表是消费侧物化数据，
不挂 assets / configs 外键。
"""

from typing import TYPE_CHECKING

from django.db import models


class Alarm(models.Model):
    """外部告警平台的推送记录：一行 = 一次告警事件的原始报文。

    ``source`` 由接收 URL 决定（SLS 告警 / 云监控告警），``payload`` 保留推送原文
    供后续富化回溯；``target`` 是告警对象标识（IP / 实例 ID 等），为富化锚点预留。
    """

    SOURCE_CHOICES = (
        ("sls", "SLS 告警"),
        ("cloudmonitor", "云监控告警（SLB 等）"),
    )

    source = models.CharField(max_length=32, choices=SOURCE_CHOICES, verbose_name="告警来源")
    subject = models.CharField(max_length=255, blank=True, default="", verbose_name="告警标题")
    severity = models.CharField(max_length=32, blank=True, default="", verbose_name="级别", help_text="按推送原文记录，不做归一映射")
    target = models.CharField(max_length=255, blank=True, default="", verbose_name="告警对象", help_text="IP / 实例 ID 等对象标识，富化锚点")
    occurred_at = models.DateTimeField(null=True, blank=True, verbose_name="发生时间")
    payload = models.JSONField(default=dict, verbose_name="原始报文")
    received_at = models.DateTimeField(auto_now_add=True, verbose_name="接收时间")

    if TYPE_CHECKING:

        def get_source_display(self) -> str: ...

    class Meta:
        verbose_name = "告警记录"
        verbose_name_plural = verbose_name
        ordering = ("-received_at", "-id")
        indexes = (models.Index(fields=["source", "-received_at"], name="idx_alarm_source_received"),)

    def __str__(self):
        return f"[{self.get_source_display()}] {self.subject or self.target or self.pk}"
