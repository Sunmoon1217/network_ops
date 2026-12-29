"""云平台 SLB 的配置行：实例 → 监听（+ 协议参数）→ 服务器组 → 后端服务器，外加实例级修饰对象。

云负载均衡没有 ``Device``（不是被管网络设备），所以这些表**不继承 ``ConfigBase``**：
归属靠实例外键限定。``purge_configs`` 按 ``ConfigBase.__subclasses__()`` 清理，不会误删；
清理走 ``prune`` 同步。字段映射与同步链路见 handbook/assets.md「云平台 SLB」。
"""

from typing import TYPE_CHECKING

from django.db import models

#: 实例环境（与 assets.models.soft_assets.ENV_* 同值；字符串重复一处避免 models 包跨域 import）
ENV_PROD = "prod"
ENV_TEST = "test"
ENVIRONMENT_CHOICES = ((ENV_PROD, "生产"), (ENV_TEST, "测试"))


class AliyunLoadBalancer(models.Model):
    """阿里云 SLB 实例：监听与服务器组的归属（云侧的「设备」）。

    ``account`` 是采集来源账号（复合键 ``云/账号``：一朵云一个实例行，云内凭证子表的
    每条 AK/SK 是一个资源集账号）；唯一键带上 account，让按账号 prune 有落点。
    """

    account = models.CharField(max_length=128, default="", verbose_name="采集账号")
    resource_set = models.CharField(max_length=64, blank=True, default="", verbose_name="资源集")
    environment = models.CharField(max_length=10, choices=ENVIRONMENT_CHOICES, default=ENV_PROD, verbose_name="环境")
    load_balancer_id = models.CharField(max_length=64, verbose_name="实例 ID")
    load_balancer_name = models.CharField(max_length=128, blank=True, default="", verbose_name="名称")
    load_balancer_status = models.CharField(max_length=32, blank=True, default="", verbose_name="实例状态")
    business_status = models.CharField(max_length=32, blank=True, default="", verbose_name="业务状态")
    spec_type = models.CharField(max_length=32, blank=True, default="", verbose_name="规格")
    address_type = models.CharField(max_length=32, blank=True, default="", verbose_name="地址类型")
    region_id = models.CharField(max_length=32, blank=True, default="", verbose_name="地域")
    vpc_id = models.CharField(max_length=64, blank=True, default="", verbose_name="所属 VPC")
    vswitch_id = models.CharField(max_length=64, blank=True, default="", verbose_name="所属交换机")
    network_type = models.CharField(max_length=32, blank=True, default="", verbose_name="网络类型")
    address = models.CharField(max_length=64, blank=True, default="", verbose_name="服务地址")
    address_ip_version = models.CharField(max_length=32, blank=True, default="", verbose_name="IP 版本")
    internet_charge_type = models.CharField(max_length=32, blank=True, default="", verbose_name="计费方式")
    bandwidth = models.IntegerField(null=True, blank=True, verbose_name="带宽")
    resource_group_id = models.CharField(max_length=64, blank=True, default="", verbose_name="资源组")
    createtime = models.DateTimeField(null=True, blank=True, verbose_name="创建时间")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云负载均衡"
        verbose_name_plural = verbose_name
        ordering = ("account", "load_balancer_id")
        constraints = (models.UniqueConstraint(fields=("account", "load_balancer_id"), name="uni_aliyun_lb_account_instance"),)

    def __str__(self):
        return f"{self.load_balancer_name or self.load_balancer_id}"


class AliyunProfile(models.Model):
    """账号级修饰对象：访问控制列表 / 服务器证书。

    与本地 ``LtmProfile`` 同构：``profile_type`` 是类型，``payload`` 装各自专有内容
    （ACL 条目 / 证书指纹与域名），不为每类再开一张表。
    ``account`` 是采集来源账号（复合键 ``云/账号``）：证书 / ACL 是**账号级清单**
    （同账号同地域共享、可跨实例复用），不挂实例，按 (account, profile_id) 做自然键。
    """

    ACL = "acl"
    SERVER_CERTIFICATE = "server_certificate"
    PROFILE_TYPE_CHOICES = ((ACL, "访问控制列表"), (SERVER_CERTIFICATE, "服务器证书"))

    account = models.CharField(max_length=128, default="", verbose_name="采集账号")
    region = models.CharField(max_length=32, blank=True, default="", verbose_name="地域")
    profile_id = models.CharField(max_length=128, verbose_name="对象 ID")
    name = models.CharField(max_length=128, blank=True, default="", verbose_name="名称")
    profile_type = models.CharField(max_length=20, choices=PROFILE_TYPE_CHOICES, verbose_name="类型")
    payload = models.JSONField(default=dict, blank=True, verbose_name="对象内容")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="描述")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    if TYPE_CHECKING:

        def get_profile_type_display(self) -> str: ...

    class Meta:
        verbose_name = "阿里云 SLB 修饰对象"
        verbose_name_plural = verbose_name
        ordering = ("profile_type", "name", "profile_id")
        constraints = (models.UniqueConstraint(fields=("account", "profile_id"), name="uni_aliyun_profile_account_id"),)

    def __str__(self):
        return f"{self.get_profile_type_display()} {self.name or self.profile_id}"


class AliyunLbListener(models.Model):
    """监听身份：实例上的一个 (前端端口, 协议)。

    只留身份与关联，协议参数在 ``AliyunProtocol``（1:1）：``AliyunLbListener`` 对应本地
    ``LtmVirtualServer``，参数块对应 ``LtmProfile``。``server_group_name`` 是冗余快照，
    列表页要展示组名，不冗余就变成逐行查组表。
    """

    load_balancer = models.ForeignKey(AliyunLoadBalancer, on_delete=models.CASCADE, related_name="listeners", verbose_name="所属实例")
    port = models.CharField(max_length=15, verbose_name="前端端口")
    protocol = models.CharField(max_length=16, verbose_name="协议")
    status = models.CharField(max_length=20, blank=True, default="", verbose_name="状态")
    backend_port = models.CharField(max_length=15, blank=True, default="", verbose_name="后端端口")
    server_group_id = models.CharField(max_length=128, blank=True, default="", verbose_name="关联服务器组 ID")
    server_group_name = models.CharField(max_length=128, blank=True, default="", verbose_name="关联服务器组")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="描述")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    if TYPE_CHECKING:
        load_balancer_id: int

    class Meta:
        verbose_name = "阿里云 SLB 监听"
        verbose_name_plural = verbose_name
        constraints = (models.UniqueConstraint(fields=["load_balancer", "port", "protocol"], name="uni_aliyun_lb_listener_port_proto"),)
        ordering = ("load_balancer", "port", "protocol")

    def __str__(self):
        # _id 是外键 attname（隐式属性，pyrefly 不识别）；不用 .pk 是为了避免 __str__ 里逐行查库
        return f"{self.load_balancer_id} {self.protocol}:{self.port}"


class AliyunProtocol(models.Model):
    """监听协议参数：四层 / 七层共用的调度、健康检查、超时与会话保持，以及 TLS / ACL 绑定。

    ``protocol`` / ``port`` 与监听重复存一份：按协议聚合查询（例如「所有 HTTPS 监听用了
    哪个 TLS 策略」）不必回连监听表。1:1 由 ``listener`` 保证。
    """

    listener = models.OneToOneField(AliyunLbListener, on_delete=models.CASCADE, related_name="protocol_config", verbose_name="所属监听")
    protocol = models.CharField(max_length=16, blank=True, default="", verbose_name="协议")
    port = models.CharField(max_length=15, blank=True, default="", verbose_name="前端端口")

    scheduler = models.CharField(max_length=32, blank=True, default="", verbose_name="调度算法")
    health_check = models.JSONField(default=dict, blank=True, verbose_name="健康检查")

    sticky_session = models.CharField(max_length=16, blank=True, default="", verbose_name="会话保持")
    sticky_session_type = models.CharField(max_length=16, blank=True, default="", verbose_name="会话保持类型")
    cookie = models.CharField(max_length=255, blank=True, default="", verbose_name="Cookie")
    cookie_timeout = models.IntegerField(null=True, blank=True, verbose_name="Cookie 超时")

    idle_timeout = models.IntegerField(null=True, blank=True, verbose_name="空闲超时")
    request_timeout = models.IntegerField(null=True, blank=True, verbose_name="请求超时")
    established_timeout = models.IntegerField(null=True, blank=True, verbose_name="连接超时")

    gzip = models.CharField(max_length=16, blank=True, default="", verbose_name="Gzip")
    x_forwarded_for = models.CharField(max_length=64, blank=True, default="", verbose_name="XForwardedFor")
    enable_http2 = models.CharField(max_length=16, blank=True, default="", verbose_name="HTTP2")

    tls_cipher_policy_id = models.CharField(max_length=128, blank=True, default="", verbose_name="TLS 加密策略 ID")
    certificate_id = models.CharField(max_length=128, blank=True, default="", verbose_name="服务器证书 ID")
    ca_certificate_id = models.CharField(max_length=128, blank=True, default="", verbose_name="CA 证书 ID")

    acl_id = models.CharField(max_length=128, blank=True, default="", verbose_name="访问控制列表 ID")
    acl_type = models.CharField(max_length=16, blank=True, default="", verbose_name="ACL 类型")
    acl_status = models.CharField(max_length=16, blank=True, default="", verbose_name="ACL 状态")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云 SLB 协议参数"
        verbose_name_plural = verbose_name
        ordering = ("listener",)

    def __str__(self):
        return f"{self.protocol}:{self.port}"


class AliyunLbServerGroup(models.Model):
    """服务器组：普通（VServerGroup）与主备（MasterSlave）两种，对应本地 ``LtmPool``。

    主备组的两个后端靠 ``AliyunLbBackendServer.is_backup`` 区分，组类型记在 ``group_type``。
    """

    VSERVER = "vserver"
    MASTER_SLAVE = "master_slave"
    GROUP_TYPE_CHOICES = ((VSERVER, "虚拟服务器组"), (MASTER_SLAVE, "主备服务器组"))

    load_balancer = models.ForeignKey(AliyunLoadBalancer, on_delete=models.CASCADE, related_name="server_groups", verbose_name="所属实例")
    server_group_id = models.CharField(max_length=128, unique=True, verbose_name="服务器组 ID")
    name = models.CharField(max_length=128, blank=True, default="", verbose_name="名称")
    group_type = models.CharField(max_length=16, choices=GROUP_TYPE_CHOICES, default=VSERVER, verbose_name="组类型")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云 SLB 服务器组"
        verbose_name_plural = verbose_name
        ordering = ("load_balancer", "name", "server_group_id")

    def __str__(self):
        return self.name or self.server_group_id


class AliyunLbBackendServer(models.Model):
    """后端服务器：权重、后端端口与主备标记，对应本地 ``LtmPoolMember``。

    ``health_status`` 是 ``DescribeHealthStatus`` 的**运行态**探测结果（normal / abnormal /
    unavailable，空=未采到），不是配置：每次同步都会覆盖，同一后端挂在多个监听下时记
    最差的那个。
    """

    server_group = models.ForeignKey(AliyunLbServerGroup, on_delete=models.CASCADE, related_name="backends", verbose_name="所属服务器组")
    server_id = models.CharField(max_length=128, verbose_name="后端 ID")
    address = models.CharField(max_length=64, blank=True, default="", verbose_name="后端地址")
    port = models.CharField(max_length=15, blank=True, default="", verbose_name="后端端口")
    weight = models.IntegerField(null=True, blank=True, verbose_name="权重")
    server_type = models.CharField(max_length=16, blank=True, default="", verbose_name="后端类型")
    is_backup = models.BooleanField(default=False, verbose_name="是否备机")
    health_status = models.CharField(max_length=16, blank=True, default="", verbose_name="健康状态")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云 SLB 后端服务器"
        verbose_name_plural = verbose_name
        ordering = ("server_group", "server_id", "port")
        constraints = (models.UniqueConstraint(fields=["server_group", "server_id", "port"], name="uni_aliyun_lb_backend_group_server_port"),)

    def __str__(self):
        return f"{self.server_id}:{self.port}"


class AliyunLbRule(models.Model):
    """转发规则（DescribeRules）：七层监听按域名 / 路径把请求转到指定服务器组。

    只有 HTTP / HTTPS 监听有规则，且接口只能按监听查，采集侧逐监听拉一次。域名与路径是
    转发条件，云侧键名（Domain / Url）以现场探活为准，不符时只改采集器那一处；目标组名
    由前端用服务器组列表关联，这里不冗余。
    """

    load_balancer = models.ForeignKey(AliyunLoadBalancer, on_delete=models.CASCADE, related_name="rules", verbose_name="所属实例")
    rule_id = models.CharField(max_length=128, unique=True, verbose_name="规则 ID")
    rule_name = models.CharField(max_length=128, blank=True, default="", verbose_name="规则名称")
    listener_port = models.CharField(max_length=15, blank=True, default="", verbose_name="监听端口")
    listener_protocol = models.CharField(max_length=16, blank=True, default="", verbose_name="监听协议")
    domain = models.CharField(max_length=255, blank=True, default="", verbose_name="转发域名")
    url = models.CharField(max_length=255, blank=True, default="", verbose_name="转发路径")
    server_group_id = models.CharField(max_length=128, blank=True, default="", verbose_name="目标服务器组 ID")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云SLB转发规则"
        verbose_name_plural = verbose_name
        ordering = ("load_balancer", "listener_port", "domain", "url")

    def __str__(self):
        return f"{self.rule_id} {self.domain}{self.url}"


class AliyunLbDefaultBackend(models.Model):
    """实例的默认后端服务器组（「实例有个单独的 BackendServers 属性」）：

    没有挂 VServerGroup / 主备组的监听直接把流量打到这组成员上（``DescribeLoadBalancerAttribute``
    的 ``BackendServers``）。与 ``AliyunLbBackendServer`` 同构但没有 ``is_backup``，归属是实例不是组。
    """

    load_balancer = models.ForeignKey(AliyunLoadBalancer, on_delete=models.CASCADE, related_name="default_backends", verbose_name="所属实例")
    server_id = models.CharField(max_length=128, verbose_name="后端 ID")
    address = models.CharField(max_length=64, blank=True, default="", verbose_name="后端地址")
    port = models.CharField(max_length=15, blank=True, default="", verbose_name="后端端口")
    weight = models.IntegerField(null=True, blank=True, verbose_name="权重")
    server_type = models.CharField(max_length=16, blank=True, default="", verbose_name="后端类型")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云 SLB 默认后端"
        verbose_name_plural = verbose_name
        constraints = (models.UniqueConstraint(fields=("load_balancer", "server_id", "port"), name="uni_aliyun_lb_default_backend_instance_server_port"),)
        ordering = ("load_balancer", "server_id", "port")

    def __str__(self):
        return f"{self.server_id}:{self.port}"
