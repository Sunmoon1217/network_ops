"""软资产扩展表（T4）：域名与负载均衡服务。

一行 = 一个归并后的资产（FQDN / ``VIP#port``），公共属性在主表 ``ConfigurationItem``。
归并链路见 handbook/assets.md「软资产归并」。
"""

from django.db import models

from .ci import CIType, _CIExtension

#: 资产环境（归并时按来源判定：云账号资源集 / 设备安全区）
ENV_PROD = "prod"
ENV_TEST = "test"
ENVIRONMENT_CHOICES = ((ENV_PROD, "生产"), (ENV_TEST, "测试"))
ENVIRONMENT_DEFAULT = ENV_PROD


class DomainAsset(_CIExtension):
    """域名资产：归并粒度是 ``fqdn + rtype + scope``（FQDN 小写、去尾点）。

    同一 FQDN 在不同记录类型 / 不同内外网 GTM 上的解析各成一行；``scope`` 按
    WideIP 来源设备判定（设备分组见 configs 侧归并链路），判定规则见
    handbook/assets.md「软资产归并」。
    """

    SCOPE_INTERNAL = "internal"
    SCOPE_EXTERNAL = "external"
    SCOPE_CHOICES = ((SCOPE_INTERNAL, "内网域名"), (SCOPE_EXTERNAL, "外网域名"))

    EXPECTED_CI_TYPE = CIType.DOMAIN

    fqdn = models.CharField(max_length=255, verbose_name="域名")
    rtype = models.CharField(max_length=64, blank=True, default="", verbose_name="记录类型")
    scope = models.CharField(max_length=10, choices=SCOPE_CHOICES, default=SCOPE_INTERNAL, verbose_name="内外网")
    environment = models.CharField(max_length=10, choices=ENVIRONMENT_CHOICES, default=ENVIRONMENT_DEFAULT, verbose_name="环境")
    ttl = models.IntegerField(null=True, blank=True, verbose_name="TTL")
    lb_mode = models.CharField(max_length=100, blank=True, default="", verbose_name="负载算法")
    pools = models.JSONField(default=list, blank=True, verbose_name="关联池")
    fallback_ips = models.JSONField(default=list, blank=True, verbose_name="回退 IP")
    vips = models.JSONField(default=list, blank=True, verbose_name="关联 VIP")
    devices = models.JSONField(default=list, blank=True, verbose_name="部署设备")
    inconsistent = models.BooleanField(default=False, verbose_name="配置不一致")
    conflict_fields = models.JSONField(default=list, blank=True, verbose_name="冲突字段")

    class Meta:
        verbose_name = "域名资产"
        verbose_name_plural = verbose_name
        ordering = ("fqdn", "rtype", "scope")
        constraints = (models.UniqueConstraint(fields=("fqdn", "rtype", "scope"), name="uni_domain_fqdn_rtype_scope"),)

    def __str__(self):
        return self.fqdn


class LoadBalancerService(_CIExtension):
    """负载均衡服务资产：归一键是 ``VIP#port``（IPv6 也用 ``#`` 分隔）。

    VIP 用 ``CharField`` 而非 ``GenericIPAddressField``：配置里的通配地址 / 非 IP 字面量
    不应在归并阶段失败。``members`` 是成员地址（``地址#端口``，与 ``DomainAsset.vips``
    同口径）。``devices`` 是本地区备主机名，``cloud_instances`` 是云负载均衡实例 ID
    （两者分开，避免把云实例名当设备主机名展示）。
    """

    EXPECTED_CI_TYPE = CIType.LOAD_BALANCER_SERVICE

    asset_key = models.CharField(max_length=255, unique=True, verbose_name="归一键")
    vip = models.CharField(max_length=255, verbose_name="VIP")
    port = models.CharField(max_length=15, blank=True, default="", verbose_name="端口")
    protocol = models.CharField(max_length=15, blank=True, default="", verbose_name="协议")
    environment = models.CharField(max_length=10, choices=ENVIRONMENT_CHOICES, default=ENVIRONMENT_DEFAULT, verbose_name="环境")
    pools = models.JSONField(default=list, blank=True, verbose_name="关联池")
    members = models.JSONField(default=list, blank=True, verbose_name="成员列表")
    profiles = models.JSONField(default=list, blank=True, verbose_name="Profile 列表")
    rules = models.JSONField(default=list, blank=True, verbose_name="iRule 列表")
    devices = models.JSONField(default=list, blank=True, verbose_name="部署设备")
    cloud_instances = models.JSONField(default=list, blank=True, verbose_name="云负载均衡实例")
    status = models.CharField(max_length=20, blank=True, default="", verbose_name="状态")
    inconsistent = models.BooleanField(default=False, verbose_name="配置不一致")
    conflict_fields = models.JSONField(default=list, blank=True, verbose_name="冲突字段")

    class Meta:
        verbose_name = "负载均衡服务资产"
        verbose_name_plural = verbose_name
        ordering = ("vip", "port")

    def __str__(self):
        return self.asset_key
