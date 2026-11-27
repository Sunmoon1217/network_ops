"""云平台 SLB 的配置行：实例 → 监听 → 服务器组 → 后端服务器。

云负载均衡没有 ``Device``（不是被管网络设备），所以这四张表**不继承 ``ConfigBase``**：
它们的归属是实例本身，靠 ``AliyunLoadBalancer`` 的外键限定。``purge_configs`` 按
``ConfigBase.__subclasses__()`` 清理，不会误删这几张表；清理走 ``prune`` 同步。
字段映射与同步链路见 handbook/assets.md「云平台 SLB」。
"""

from django.db import models


class AliyunLoadBalancer(models.Model):
    """阿里云 SLB 实例：监听与服务器组的归属（云侧的「设备」）。"""

    load_balancer_id = models.CharField(max_length=64, unique=True, verbose_name="实例 ID")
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
        ordering = ("load_balancer_id",)

    def __str__(self):
        return f"{self.load_balancer_name or self.load_balancer_id}"


class AliyunLbListener(models.Model):
    """监听：实例上的一个 (前端端口, 协议)，对应本地 ``LtmVirtualServer``。

    ``server_group_name`` 是冗余快照：列表页要展示组名，不冗余就变成逐行查组表。
    """

    load_balancer = models.ForeignKey(AliyunLoadBalancer, on_delete=models.CASCADE, related_name="listeners", verbose_name="所属实例")
    port = models.CharField(max_length=15, verbose_name="前端端口")
    protocol = models.CharField(max_length=16, verbose_name="协议")
    status = models.CharField(max_length=20, blank=True, default="", verbose_name="状态")
    backend_port = models.CharField(max_length=15, blank=True, default="", verbose_name="后端端口")
    scheduler = models.CharField(max_length=32, blank=True, default="", verbose_name="调度算法")
    health_check = models.JSONField(default=dict, blank=True, verbose_name="健康检查")
    certificate_id = models.CharField(max_length=128, blank=True, default="", verbose_name="证书 ID")
    server_group_id = models.CharField(max_length=128, blank=True, default="", verbose_name="关联服务器组 ID")
    server_group_name = models.CharField(max_length=128, blank=True, default="", verbose_name="关联服务器组")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="描述")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云 SLB 监听"
        verbose_name_plural = verbose_name
        constraints = (models.UniqueConstraint(fields=["load_balancer", "port", "protocol"], name="uni_aliyun_lb_listener_port_proto"),)
        ordering = ("load_balancer", "port", "protocol")

    def __str__(self):
        return f"{self.load_balancer_id} {self.protocol}:{self.port}"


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
    """后端服务器：权重、后端端口与主备标记，对应本地 ``LtmPoolMember``。"""

    server_group = models.ForeignKey(AliyunLbServerGroup, on_delete=models.CASCADE, related_name="backends", verbose_name="所属服务器组")
    server_id = models.CharField(max_length=128, verbose_name="后端 ID")
    address = models.CharField(max_length=64, blank=True, default="", verbose_name="后端地址")
    port = models.CharField(max_length=15, blank=True, default="", verbose_name="后端端口")
    weight = models.IntegerField(null=True, blank=True, verbose_name="权重")
    server_type = models.CharField(max_length=16, blank=True, default="", verbose_name="后端类型")
    is_backup = models.BooleanField(default=False, verbose_name="是否备机")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云 SLB 后端服务器"
        verbose_name_plural = verbose_name
        constraints = (models.UniqueConstraint(fields=["server_group", "server_id", "port"], name="uni_aliyun_lb_backend_group_server_port"),)
        ordering = ("server_group", "server_id", "port")

    def __str__(self):
        return f"{self.server_id}:{self.port}"
