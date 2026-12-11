"""链路采集目标表（原 ``conf/links.json`` 的数据库化，单表）。

迁移历史留在本 app 的 label ``operator``（0006 建表）；表名沿用 Django 按 app label
的默认约定。面板与 scope 分组由前端每张图自行声明，后端只存采集目标；
链路类型用于大屏「链路运行总览」的分类统计（折线图仍按 scope 分组）；
采集器读配置只经 ``link_config.load_links_config``。
"""

from django.db import models


class LinkType(models.TextChoices):
    """链路类型：总览卡片按它聚合。"""

    INTERNET = "internet", "互联网链路"
    THIRD_PARTY = "third_party", "三方/人行专线"
    WAN = "wan", "广域网链路"
    FIREWALL = "firewall", "防火墙链路"


class LinkTarget(models.Model):
    """一条链路采集目标：scope/subject 是稳定数据键，label 用于展示，host/ifname 只给采集侧。

    种子文件（默认 ``conf/links.json``，不入库、可以不存在）经 ``manage.py migrate_links_to_db`` 导入，
    之后以本表为唯一权威源，admin 可改；采集器读配置只经 ``link_config.load_links_config``。
    """

    link_type = models.CharField(
        max_length=16,
        choices=LinkType.choices,
        default=LinkType.INTERNET,
        verbose_name="链路类型",
    )
    link_group = models.CharField(max_length=32, verbose_name="链路组")
    link_name = models.CharField(max_length=64, verbose_name="链路名")
    label = models.CharField(max_length=64, verbose_name="展示名")
    host = models.CharField(max_length=128, verbose_name="Zabbix 主机名")
    ifname = models.CharField(max_length=128, verbose_name="接口名")
    enabled = models.BooleanField(default=True, verbose_name="启用")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "链路采集目标"
        verbose_name_plural = verbose_name
        constraints = (models.UniqueConstraint(fields=["link_group", "link_name"], name="uni_ingest_link_target"),)
        ordering = ("link_group", "link_name")

    def __str__(self):
        return f"{self.link_group}/{self.link_name} @{self.host}"
