"""链路配置三张表：链路分组 / 链路面板 / 链路采集目标（原 ``conf/links.json`` 的数据库化）。

迁移历史留在本 app 的 label ``operator``（0006 建表）；表名沿用 Django 按 app label
的默认约定。采集器读配置只经 ``link_config.load_links_config``。
"""

from django.db import models


class LinkScope(models.Model):
    """链路分组：scope slug → 中文名（对应 ``conf/links.json`` 的 scopes）。"""

    group = models.CharField(max_length=32, unique=True, verbose_name="分组标识")
    label = models.CharField(max_length=64, verbose_name="中文名")

    class Meta:
        verbose_name = "链路分组"
        verbose_name_plural = verbose_name
        ordering = ("id",)

    def __str__(self):
        return f"{self.group} ({self.label})"


class LinkPanel(models.Model):
    """大屏一张链路图：图题与包含的 scope 列表（列表顺序即展示顺序）。"""

    panel_id = models.CharField(max_length=32, unique=True, verbose_name="面板标识")
    label = models.CharField(max_length=64, verbose_name="图题")
    scopes = models.JSONField(default=list, verbose_name="包含的分组")

    class Meta:
        verbose_name = "链路面板"
        verbose_name_plural = verbose_name
        ordering = ("id",)

    def __str__(self):
        return f"{self.panel_id} ({self.label})"


class LinkTarget(models.Model):
    """一条链路采集目标：scope/subject 是稳定数据键，label 用于展示，host/ifname 只给采集侧。

    种子数据来自 ``conf/links.json``（``manage.py migrate_links_to_db`` 导入），
    之后以本表为唯一权威源，admin 可改；采集器读配置只经 ``link_config.load_links_config``。
    """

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
