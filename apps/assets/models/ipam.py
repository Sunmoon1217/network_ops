"""IPAM 模型（标签 / 网段 / IP 地址 / 网段使用率快照）。

``Subnet`` / ``IPAddress`` 是登记进 CI 主表的软资产（T4 存量登记）；位置维度
（数据中心 / 安全区）与归属设备都是 ``SET_NULL``，资产身份不依赖它们。
"""

from typing import TYPE_CHECKING

from django.db import models
from django.db.models import QuerySet

from .dcim import DataCenter, SecurityZone
from .device import Device


class Tag(models.Model):
    """标签"""

    name = models.CharField(max_length=50, unique=True, verbose_name="标签名称")
    color = models.CharField(max_length=7, default="#3b82f6", verbose_name="颜色")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")

    class Meta:
        verbose_name = "标签"
        verbose_name_plural = verbose_name
        ordering = ("name",)

    def __str__(self):
        return self.name


class Subnet(models.Model):
    """网段"""

    # IPv6 CIDR 全展开最长 43 字符（ffff:...:ffff/128），18 只够 IPv4，故取 45
    network = models.CharField(max_length=45, unique=True, verbose_name="网段 (CIDR)")
    tags = models.ManyToManyField(Tag, blank=True, related_name="subnets", verbose_name="标签")
    parent = models.ForeignKey("self", on_delete=models.CASCADE, null=True, blank=True, related_name="children", verbose_name="父网段")
    gateway = models.GenericIPAddressField(null=True, blank=True, verbose_name="默认网关")
    vlan = models.CharField(max_length=20, blank=True, default="", verbose_name="VLAN")
    datacenter = models.ForeignKey(DataCenter, on_delete=models.SET_NULL, null=True, blank=True, related_name="subnets", verbose_name="数据中心")
    security_zone = models.ForeignKey(SecurityZone, on_delete=models.SET_NULL, null=True, blank=True, related_name="subnets", verbose_name="安全区")
    vrf = models.CharField(max_length=50, blank=True, default="", verbose_name="所属VRF")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="描述")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    if TYPE_CHECKING:
        children: QuerySet["Subnet"]
        ip_addresses: QuerySet["IPAddress"]

    class Meta:
        verbose_name = "网段"
        verbose_name_plural = verbose_name
        ordering = ("network",)

    def __str__(self):
        tag_names = ", ".join(self.tags.values_list("name", flat=True))
        return f"{self.network}" + (f" [{tag_names}]" if tag_names else "")

    @property
    def total_ips(self):
        import ipaddress

        try:
            return ipaddress.ip_network(self.network, strict=False).num_addresses - 2
        except Exception:
            return 0

    @property
    def used_ips(self):
        if not self.pk:
            return 0
        return self.ip_addresses.filter(status="used").count()

    @property
    def utilization(self):
        total = self.total_ips
        if total <= 0:
            return 0
        return round(self.used_ips / total * 100, 1)


class IPAddress(models.Model):
    """IP地址"""

    ip_address = models.GenericIPAddressField(unique=True, verbose_name="IP地址")
    subnet = models.ForeignKey(Subnet, on_delete=models.SET_NULL, null=True, blank=True, related_name="ip_addresses", verbose_name="所属网段")
    security_zone = models.ForeignKey(
        SecurityZone,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ip_addresses",
        verbose_name="安全区",
    )
    status = models.CharField(
        max_length=20,
        choices=[("used", "已使用"), ("reserved", "预留"), ("available", "可用")],
        default="used",
        verbose_name="状态",
    )
    device = models.ForeignKey(Device, on_delete=models.SET_NULL, null=True, blank=True, related_name="ip_addresses", verbose_name="关联设备")
    interface = models.CharField(max_length=100, blank=True, default="", verbose_name="关联接口")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="描述")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "IP地址"
        verbose_name_plural = verbose_name
        ordering = ("ip_address",)

    def __str__(self):
        return self.ip_address


class SubnetUsageLog(models.Model):
    """子网 IP 使用率快照（定时记录）"""

    subnet = models.ForeignKey(Subnet, on_delete=models.CASCADE, related_name="usage_logs", verbose_name="网段")
    total_ips = models.PositiveIntegerField(default=0, verbose_name="总 IP 数")
    used_ips = models.PositiveIntegerField(default=0, verbose_name="已使用")
    utilization = models.FloatField(default=0, verbose_name="使用率 (%)")
    recorded_at = models.DateTimeField(auto_now_add=True, verbose_name="记录时间")

    class Meta:
        verbose_name = "子网使用率"
        verbose_name_plural = verbose_name
        ordering = ("-recorded_at",)

    def __str__(self):
        return f"{self.subnet.network} @ {self.recorded_at:%Y-%m-%d %H:%M}"
