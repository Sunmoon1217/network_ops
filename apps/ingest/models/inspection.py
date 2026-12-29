"""巡检模型：统一目标表（主题 + 主机/监控项参数及 ID 缓存）、历史明细表、日统计表、批次表。

2026-12 从 analysis 迁入（原 ``analysis_inspection*`` 表经迁移重命名，历史数据不动）：
任何 Zabbix 巡检/指标采集共用一套目标定义：hostid / itemids 已缓存则直接用，
否则按 host_param / item_param 解析并由写库任务回写缓存。采集引擎在
``ingest.collectors.inspection``（只调 Zabbix 产纯 dict），写库在两阶段任务的
写库阶段唯一负责；历史明细每天一行、按 ``date`` 独立保留（滚存由
``ingest.prune_inspection`` 建任务、``ingest.run_inspection_prune_stage`` 清理）；
同一天重跑走 upsert，不产生重复。设计链路见 handbook/ingest.md「巡检」。
"""

from datetime import time
from typing import TYPE_CHECKING

from django.db import models


class InspectionConfig(models.Model):
    """巡检全局配置（单例）：调度时间点 + 每次采集的时间范围。

    beat 每分钟触发 ``ingest.inspection_tick``，到点且 ``last_dispatch_date`` 不是今天
    才投递，避免同一分钟 / 同一天重复采集。时间范围按自然日内的 ``[开始, 结束]`` 取样本。
    保留天数由每日滚存任务读取：0 = 永久保留（清理直接跳过）。
    """

    schedule_hour = models.PositiveSmallIntegerField(default=23, verbose_name="巡检时间点-时")
    schedule_minute = models.PositiveSmallIntegerField(default=50, verbose_name="巡检时间点-分")
    window_start = models.TimeField(default=time(0, 0), verbose_name="巡检时间范围-开始")
    window_end = models.TimeField(default=time(23, 59), verbose_name="巡检时间范围-结束")
    retention_days = models.PositiveIntegerField(default=365, verbose_name="保留天数", help_text="巡检历史保留天数，0 = 永久保留（每日滚存跳过）")
    last_dispatch_date = models.DateField(null=True, blank=True, verbose_name="最近投递日期")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "巡检配置"
        verbose_name_plural = verbose_name

    @classmethod
    def load(cls) -> "InspectionConfig":
        """取单例（pk=1），不存在时用默认值创建。"""
        config, _ = cls.objects.get_or_create(pk=1)
        return config

    def __str__(self):
        return f"{self.schedule_hour:02d}:{self.schedule_minute:02d} {self.window_start}-{self.window_end}"


class InspectionTarget(models.Model):
    """Zabbix 巡检统一目标：一行 = 一个主题下的一台主机 + 一组监控项参数。

    ``hostid`` / ``itemids`` 是解析结果的缓存：留空时采集引擎按 ``host_param`` /
    ``item_param`` 搜索 Zabbix，写库任务把解析结果回写到这两个字段，之后直接按 ID 取数。
    """

    topic = models.CharField(max_length=128, verbose_name="巡检主题")
    host_param = models.CharField(max_length=128, verbose_name="主机参数")
    hostid = models.CharField(max_length=64, blank=True, default="", verbose_name="主机ID缓存")
    item_param = models.CharField(max_length=256, blank=True, default="", verbose_name="监控项参数")
    itemids = models.JSONField(default=list, blank=True, verbose_name="监控项ID缓存")
    enabled = models.BooleanField(default=True, verbose_name="启用")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "巡检目标"
        verbose_name_plural = verbose_name
        constraints = (models.UniqueConstraint(fields=["topic", "host_param", "item_param"], name="uni_inspection_target"),)
        ordering = ("topic", "host_param", "item_param")

    def __str__(self):
        return f"{self.topic}: {self.host_param}@{self.item_param}"


class InspectionSample(models.Model):
    """巡检历史明细：目标监控项的原始样本，一行一个 ``(目标, 监控项, 采样时刻)``。

    ``date`` 是本地时区的业务日期（与窗口分桶口径一致），供查询与滚存；同区间重采
    按 ``(target, itemid, clock)`` 唯一键先删后插，不产生重复。
    """

    target = models.ForeignKey(InspectionTarget, on_delete=models.CASCADE, related_name="samples", verbose_name="巡检目标")
    date = models.DateField(verbose_name="业务日期")
    itemid = models.CharField(max_length=64, verbose_name="监控项ID")
    clock = models.BigIntegerField(verbose_name="采样时刻(unix秒)")
    value = models.FloatField(verbose_name="样本值")

    if TYPE_CHECKING:
        target_id: int

    class Meta:
        verbose_name = "巡检历史明细"
        verbose_name_plural = verbose_name
        constraints = (models.UniqueConstraint(fields=["target", "itemid", "clock"], name="uni_inspection_sample"),)
        indexes = (models.Index(fields=["date"], name="idx_inspection_sample_date"),)
        ordering = ("-date", "target_id", "itemid", "clock")

    def __str__(self):
        # _id 是外键 attname（隐式属性，pyrefly 不识别）；不用 .pk 是为了避免 __str__ 里逐行查库
        return f"{self.target_id}@{self.itemid} {self.clock}"  # pyrefly: ignore


class InspectionMetricDaily(models.Model):
    """巡检日统计：目标一天一行，样本按自然日合并算日均 / 峰值 / 最低 / 样本数。

    一行目标可能解析出多个监控项（多核 CPU、多方向带宽），样本合并参与统计；
    ``NULL`` 表示当天无样本，不用 0 伪装（避免把采集中断显示成 0 负载）。
    """

    target = models.ForeignKey(InspectionTarget, on_delete=models.CASCADE, related_name="metrics", verbose_name="巡检目标")
    date = models.DateField(verbose_name="业务日期")
    host = models.CharField(max_length=128, blank=True, default="", verbose_name="主机名")
    avg = models.FloatField(null=True, verbose_name="日均")
    max = models.FloatField(null=True, verbose_name="峰值")
    min = models.FloatField(null=True, verbose_name="最低")
    samples = models.PositiveIntegerField(default=0, verbose_name="样本数")

    if TYPE_CHECKING:
        target_id: int

    class Meta:
        verbose_name = "巡检日统计"
        verbose_name_plural = verbose_name
        constraints = (models.UniqueConstraint(fields=["target", "date"], name="uni_inspection_metric_day"),)
        indexes = (models.Index(fields=["date"], name="idx_inspection_metric_date"),)
        ordering = ("-date", "target_id")

    def __str__(self):
        # _id 是外键 attname（隐式属性，pyrefly 不识别）；不用 .pk 是为了避免 __str__ 里逐行查库
        return f"{self.target_id}@{self.date}"  # pyrefly: ignore


class InspectionRun(models.Model):
    """巡检批次：一天一条，记录成功/失败与采集条数，作为数据新鲜度来源。"""

    STATUS_CHOICES = (
        ("success", "成功"),
        ("failed", "失败"),
    )

    date = models.DateField(unique=True, verbose_name="业务日期")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, verbose_name="结果")
    target_count = models.PositiveIntegerField(default=0, verbose_name="目标条数")
    sample_count = models.PositiveIntegerField(default=0, verbose_name="样本条数")
    error = models.TextField(blank=True, default="", verbose_name="错误信息")
    started_at = models.DateTimeField(verbose_name="开始时间")
    finished_at = models.DateTimeField(null=True, blank=True, verbose_name="结束时间")

    class Meta:
        verbose_name = "巡检批次"
        verbose_name_plural = verbose_name
        ordering = ("-date",)

    def __str__(self):
        return f"{self.date} {self.status}"
