"""设备台账模型（厂商 / 型号 / 设备 / 设备组）与服务器负责人映射。

``Device`` 的位置走 DCIM（``idc`` / ``cabinet`` 外键）+ 位置二态（``racked`` /
``location_display``，未上架看 ``storage_location``）；管理地址与凭据在 ``AssetAccess``。
"""

from typing import TYPE_CHECKING

from django.db import models
from django.db.models import QuerySet

from .dcim import Cabinet, DataCenter, SecurityZone, cabinet_location_label


class Vendor(models.Model):
    name = models.CharField(max_length=50, unique=True, verbose_name="厂商名称")
    name_en = models.CharField(max_length=100, blank=True, default="", verbose_name="英文名")
    abbr = models.CharField(max_length=20, blank=True, default="", verbose_name="缩写")

    class Meta:
        verbose_name = "设备厂商"
        verbose_name_plural = verbose_name
        ordering = ("name",)

    def __str__(self):
        return self.name


class DeviceModel(models.Model):
    name = models.CharField(max_length=100, unique=True, verbose_name="设备型号")
    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name="device_models", verbose_name="所属厂商")

    if TYPE_CHECKING:
        vendor_id: int

    class Meta:
        verbose_name = "设备型号"
        verbose_name_plural = verbose_name
        ordering = ("name",)

    def __str__(self):
        return f"{self.vendor.name} {self.name}"


class Device(models.Model):
    DEVICE_TYPE_CHOICES = (
        ("firewall", "防火墙"),
        ("switch", "交换机"),
        ("slb", "服务器负载均衡"),
        ("gslb", "全局负载均衡"),
        ("router", "路由器"),
        ("server", "服务器"),
        ("dns", "域名解析"),
        ("dwdm", "波分复用"),
        ("internalac", "上网行为管理"),
        ("wirelessac", "无线控制器"),
    )

    hostname = models.CharField(max_length=100, unique=True, verbose_name="主机名")
    device_model = models.ForeignKey(
        DeviceModel,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="devices",
        verbose_name="设备型号",
    )
    device_type = models.CharField(max_length=50, choices=DEVICE_TYPE_CHOICES, verbose_name="设备类型")
    idc = models.ForeignKey(
        DataCenter,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="devices",
        verbose_name="数据中心",
    )
    cabinet = models.ForeignKey(
        Cabinet,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="devices",
        verbose_name="所属机柜",
    )
    security_zone = models.ForeignKey(
        SecurityZone,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="devices",
        verbose_name="安全区",
    )
    u_position = models.PositiveIntegerField(blank=True, null=True, verbose_name="起始U位")
    height = models.PositiveIntegerField(default=1, verbose_name="设备高度(U)")
    # 位置二态：cabinet 非空即已上架（上架分支见 location_display），为空时看存储位置
    storage_location = models.CharField(max_length=255, blank=True, default="", verbose_name="存储位置")
    remark = models.TextField(blank=True, default="", verbose_name="备注")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "网络设备"
        verbose_name_plural = verbose_name
        ordering = ("hostname",)

    def __str__(self):
        return self.hostname

    @property
    def racked(self) -> bool:
        """上架状态由 cabinet 派生，不落状态字段避免两处漂移；FK 为空时访问不发查询。"""
        return self.cabinet is not None

    @property
    def location_display(self) -> str:
        """已上架给机柜链（含 U 位），未上架给存储位置；两者都空给空串。"""
        return cabinet_location_label(self.cabinet, self.u_position) or self.storage_location


class DeviceGroup(models.Model):
    """设备组。堆叠组内多台物理设备共用一个配置文件，备机配置归属主设备。"""

    GROUP_TYPE_CHOICES = (
        ("cluster", "集群"),
        ("ha", "主备"),
        ("failover", "故障接管"),
        ("stack", "堆叠"),
        ("single", "单机"),
    )

    name = models.CharField(max_length=100, unique=True, verbose_name="设备组名称")
    group_type = models.CharField(max_length=20, choices=GROUP_TYPE_CHOICES, default="single", verbose_name="组类型")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="描述")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")

    if TYPE_CHECKING:
        members: QuerySet["DeviceGroupMember"]

        def get_group_type_display(self) -> str: ...

    class Meta:
        verbose_name = "设备组"
        verbose_name_plural = verbose_name
        ordering = ("name",)

    def __str__(self):
        return f"{self.name} ({self.get_group_type_display()})"

    if TYPE_CHECKING:
        device_id: int


class DeviceGroupMember(models.Model):
    """设备组成员。同一设备可加入多个组，故不对设备做唯一限制。"""

    ROLE_CHOICES = (
        ("master", "主"),
        ("backup", "备"),
        ("member", "成员"),
    )

    group = models.ForeignKey(DeviceGroup, on_delete=models.CASCADE, related_name="members", verbose_name="设备组")
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="group_memberships", verbose_name="设备")
    device_role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="member", verbose_name="设备角色")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")

    class Meta:
        verbose_name = "设备组成员"
        verbose_name_plural = verbose_name
        constraints = (models.UniqueConstraint(fields=["group", "device"], name="uni_group_member"),)
        ordering = ("group", "device", "-pk")

    def __str__(self):
        return f"{self.group.name} / {self.device.hostname} ({self.device_role})"

    if TYPE_CHECKING:
        device_id: int


class ServerOwner(models.Model):
    """服务器 IP 与负责人的对应关系（人工维护，不进 ``ConfigBase``）。

    ``ip`` 是查询键，用 ``GenericIPAddressField`` 统一 IPv6 小写压缩。
    """

    STATUS_CHOICES = (("enabled", "启用"), ("disabled", "停用"))

    hostname = models.CharField(max_length=255, blank=True, default="", verbose_name="主机名")
    ip = models.GenericIPAddressField(unique=True, verbose_name="IP 地址")
    owner = models.CharField(max_length=255, blank=True, default="", verbose_name="负责人")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="enabled", verbose_name="状态")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "服务器负责人"
        verbose_name_plural = verbose_name
        ordering = ("ip",)

    def __str__(self):
        return f"{self.ip} - {self.owner}" if self.owner else self.ip
