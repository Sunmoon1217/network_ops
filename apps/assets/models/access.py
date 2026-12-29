"""资产接入信息：一条 CI 上的一种接入方式（SSH / SNMP / IPMI ...）。

统一承载管理地址与连接凭据，替代原先散落的 ``Device.ip_address`` /
``DeviceConnection`` / ``PhysicalServer.mgmt_ip`` / ``VirtualMachine.mgmt_ip``。
凭据只在 ``assets.services.access`` 里读取，HTTP 响应不得直接序列化本表。
"""

from typing import TYPE_CHECKING

from django.db import models

from .ci import CIType, ConfigurationItem


class AccessType:
    """接入方式标识（与 ``DeviceConnection.connection_type`` 的 netmiko/napalm 区分开）。"""

    SSH = "ssh"
    SNMP = "snmp"
    IPMI = "ipmi"
    NETCONF = "netconf"
    HTTP = "http"
    TELNET = "telnet"
    WINRM = "winrm"


ACCESS_TYPE_CHOICES = (
    (AccessType.SSH, "SSH"),
    (AccessType.SNMP, "SNMP"),
    (AccessType.IPMI, "IPMI"),
    (AccessType.NETCONF, "NETCONF"),
    (AccessType.HTTP, "HTTP"),
    (AccessType.TELNET, "Telnet"),
    (AccessType.WINRM, "WinRM"),
)

#: 端口留空（0）时按接入方式取默认端口
DEFAULT_PORTS = {
    AccessType.SSH: 22,
    AccessType.SNMP: 161,
    AccessType.IPMI: 623,
    AccessType.NETCONF: 830,
    AccessType.HTTP: 443,
    AccessType.TELNET: 23,
    AccessType.WINRM: 5985,
}

PURPOSE_CHOICES = (
    ("default", "默认"),
    ("admin", "管理员"),
    ("operator", "操作员"),
    ("readonly", "只读"),
)

AUTH_TYPE_CHOICES = (
    ("none", "无需认证"),
    ("password", "密码"),
    ("ssh_key", "SSH 密钥"),
    ("token", "Token"),
    ("community", "SNMP 团体字"),
    ("snmp_v3", "SNMPv3"),
)

#: 只有这三类资产有接入信息；数据库层不做 CHECK，``save()`` 兜住 ORM 直写
ACCESS_CI_TYPES = frozenset({CIType.DEVICE, CIType.PHYSICAL_SERVER, CIType.VIRTUAL_MACHINE})


class AssetAccess(models.Model):
    """一台资产的一种接入配置；``(ci, access_type, purpose)`` 唯一。

    - 管理地址优先带外；虚拟机等没有带外的资产自然用带内地址。带内 / 带外**不落字段**，
      因为当前没有消费方，它是录入规则而非数据属性。
    - 堆叠组只有主设备（配置属主）持有接入信息，备机共用主设备的管理地址。
    - 纯文本存储与本项目其它凭据（``core.IntegrationCredential``）一致，本轮不做加密。
    """

    ci = models.ForeignKey(
        ConfigurationItem,
        on_delete=models.CASCADE,
        related_name="accesses",
        verbose_name="配置项",
    )
    access_type = models.CharField(max_length=20, choices=ACCESS_TYPE_CHOICES, default=AccessType.SSH, verbose_name="接入方式")
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES, default="default", verbose_name="用途")
    address = models.GenericIPAddressField(null=True, blank=True, db_index=True, verbose_name="接入地址")
    port = models.PositiveIntegerField(default=0, verbose_name="端口", help_text="0 表示按接入方式取默认端口")
    driver = models.CharField(max_length=50, blank=True, default="", verbose_name="驱动/平台")
    auth_type = models.CharField(max_length=20, choices=AUTH_TYPE_CHOICES, default="none", verbose_name="认证方式")
    username = models.CharField(max_length=100, blank=True, default="", verbose_name="用户名")
    password = models.CharField(max_length=255, blank=True, default="", verbose_name="密码")
    secondary_password = models.CharField(max_length=255, blank=True, default="", verbose_name="第二密码")
    enable_password = models.CharField(max_length=255, blank=True, default="", verbose_name="Enable密码")
    token = models.CharField(max_length=512, blank=True, default="", verbose_name="Token")
    private_key = models.TextField(blank=True, default="", verbose_name="私钥")
    key_passphrase = models.CharField(max_length=255, blank=True, default="", verbose_name="私钥口令")
    options = models.JSONField(default=dict, blank=True, verbose_name="协议参数", help_text="非敏感参数，如 SNMPv3 算法、HTTP 路径")
    timeout = models.PositiveIntegerField(default=30, verbose_name="连接超时(秒)")
    enabled = models.BooleanField(default=True, verbose_name="启用")
    remark = models.TextField(blank=True, default="", verbose_name="备注")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    if TYPE_CHECKING:
        ci_id: int

    class Meta:
        verbose_name = "资产接入信息"
        verbose_name_plural = verbose_name
        ordering = ("ci", "access_type", "purpose")
        constraints = (models.UniqueConstraint(fields=["ci", "access_type", "purpose"], name="uni_asset_access_ci_type_purpose"),)
        indexes = (models.Index(fields=("access_type", "purpose"), name="asset_access_type_purpose_idx"),)

    def save(self, *args, **kwargs):
        if self.ci.ci_type not in ACCESS_CI_TYPES:
            raise ValueError(f"AssetAccess 不支持 ci_type={self.ci.ci_type}；只允许 {sorted(ACCESS_CI_TYPES)}")
        if not self.port:
            self.port = DEFAULT_PORTS.get(self.access_type, 0)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.ci.ci_id} {self.access_type}/{self.purpose} {self.address or '-'}"


class AccessCommand(models.Model):
    """接入信息的常用命令：一条对应一种查询需求（如「接口检查」），可含一条或多条命令。"""

    access = models.ForeignKey(
        AssetAccess,
        on_delete=models.CASCADE,
        related_name="commands",
        verbose_name="接入信息",
    )
    name = models.CharField(max_length=100, verbose_name="查询需求")
    commands = models.JSONField(default=list, blank=True, verbose_name="命令列表", help_text='一条或多条命令，如 ["display version"]')
    remark = models.TextField(blank=True, default="", verbose_name="备注")
    sort_order = models.PositiveIntegerField(default=0, verbose_name="排序")
    enabled = models.BooleanField(default=True, verbose_name="启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    if TYPE_CHECKING:
        access_id: int

    class Meta:
        verbose_name = "常用命令"
        verbose_name_plural = verbose_name
        ordering = ("access", "sort_order", "id")
        constraints = (models.UniqueConstraint(fields=["access", "name"], name="uni_access_command_access_name"),)
        indexes = (models.Index(fields=("access", "enabled"), name="acc_cmd_access_enabled_idx"),)

    def __str__(self):
        return f"{self.access_id} {self.name}"
