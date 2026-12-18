"""软资产大表（域名资产关联关系）快照行：重建任务的落库产物，读接口只查库。"""

from django.db import models


class InternetSoftRow(models.Model):
    """一行 = 一条完整链路，全字段口径由 ``analysis.internet_soft.build_soft_rows`` 产出。

    ``payload`` 存全字段行（含 fqdn / 资产维度）；``fqdn`` 与 ``asset_key``
    （资产归并键 ``fqdn#rtype#scope``）单列冗余做过滤索引；``seq`` 是重建时
    的全局产生顺序，读接口按它排序，分页口径与现算一致；全部行共享 ``generated_at``。
    """

    seq = models.BigIntegerField("产生顺序", db_index=True)
    fqdn = models.CharField("域名", max_length=255, db_index=True)
    asset_key = models.CharField("资产归并键", max_length=340, db_index=True)
    generated_at = models.DateTimeField("重建时间")
    payload = models.JSONField("全字段行")

    class Meta:
        ordering = ["seq"]

    def __str__(self) -> str:
        return f"{self.asset_key}#{self.seq}"
