"""云资源缓存表：阿里云 VPC / VSwitch 的本地副本（自原 ``apps/cloud`` 迁入）。

这些行是**外部事实的缓存**，不是人工维护的资产：随时可以整表重建，因此不挂任何源表外键。
它们与 ``ConfigurationItem`` 同处 assets，是为了将来能把云上资源（VPC ⊃ VSwitch ⊃ ECS）
与机房设备放进同一张资产图做关联查询。同步动作在 ingest 的采集器，见 handbook/assets.md
「云资源缓存」。

云负载均衡的实例 / 监听 / 服务器组 / 后端服务器是**配置行**，归 ``configs.models.cloud_lb``。
"""

from django.db import models


class AliyunVPC(models.Model):
    """阿里云 VPC"""

    vpc_id = models.CharField(max_length=64, unique=True, verbose_name="VPC ID")
    vpc_name = models.CharField(max_length=128, blank=True, null=True, verbose_name="名称")
    description = models.TextField(blank=True, null=True, verbose_name="描述")
    cidr_block = models.CharField(max_length=32, blank=True, null=True, verbose_name="IPv4 网段")
    ipv6_cidr_block = models.CharField(max_length=64, blank=True, null=True, verbose_name="IPv6 网段")
    owner_id = models.CharField(max_length=64, blank=True, null=True, verbose_name="Owner ID")
    region_id = models.CharField(max_length=32, blank=True, null=True, verbose_name="地域")
    resource_group_id = models.CharField(max_length=64, blank=True, null=True, verbose_name="资源组")
    vrouter_id = models.CharField(max_length=64, blank=True, null=True, verbose_name="路由表 ID")
    status = models.CharField(max_length=32, blank=True, null=True, verbose_name="状态")
    creation_time = models.DateTimeField(blank=True, null=True, verbose_name="创建时间")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    nat_gateway_ids = models.JSONField(blank=True, null=True, verbose_name="NAT 网关 ID")
    router_table_ids = models.JSONField(blank=True, null=True, verbose_name="路由表 ID 列表")
    secondary_cidr_blocks = models.JSONField(blank=True, null=True, verbose_name="附加网段")
    user_cidrs = models.JSONField(blank=True, null=True, verbose_name="用户网段")
    vswitch_ids = models.JSONField(blank=True, null=True, verbose_name="交换机 ID 列表")

    class Meta:
        verbose_name = "阿里云 VPC"
        verbose_name_plural = verbose_name
        ordering = ("vpc_id",)

    def __str__(self):
        return f"{self.vpc_name} ({self.vpc_id})"


class AliyunVSwitch(models.Model):
    """阿里云 VSwitch"""

    vswitch_id = models.CharField(max_length=64, unique=True, verbose_name="交换机 ID")
    vswitch_name = models.CharField(max_length=128, blank=True, null=True, verbose_name="名称")
    description = models.TextField(blank=True, null=True, verbose_name="描述")
    vpc_id = models.CharField(max_length=64, blank=True, null=True, verbose_name="所属 VPC")
    cidr_block = models.CharField(max_length=32, blank=True, null=True, verbose_name="IPv4 网段")
    ipv6_cidr_block = models.CharField(max_length=64, blank=True, null=True, verbose_name="IPv6 网段")
    zone_id = models.CharField(max_length=32, blank=True, null=True, verbose_name="可用区")
    available_ip_address_count = models.IntegerField(blank=True, null=True, verbose_name="可用 IP 数")
    status = models.CharField(max_length=32, blank=True, null=True, verbose_name="状态")
    creation_time = models.DateTimeField(blank=True, null=True, verbose_name="创建时间")
    resource_group_id = models.CharField(max_length=64, blank=True, null=True, verbose_name="资源组")
    network_acl_id = models.CharField(max_length=64, blank=True, null=True, verbose_name="网络 ACL")

    route_table = models.JSONField(blank=True, null=True, verbose_name="路由表")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云交换机"
        verbose_name_plural = verbose_name
        ordering = ("vswitch_id",)

    def __str__(self):
        return f"{self.vswitch_name} ({self.vswitch_id})"


class AliyunVRouterTable(models.Model):
    """阿里云 VPC 路由表：系统路由表与自定义路由表。

    路由条目内嵌在 routes JSON 里：它们是路由表的从属明细，目前没有跨表查询需求，
    与 AliyunVSwitch.route_table 同一取舍；真需要按条目检索时再抽子表。
    """

    route_table_id = models.CharField(max_length=64, unique=True, verbose_name="路由表 ID")
    route_table_name = models.CharField(max_length=128, blank=True, null=True, verbose_name="名称")
    vrouter_id = models.CharField(max_length=64, blank=True, null=True, verbose_name="所属 VRouter")
    vpc_id = models.CharField(max_length=64, blank=True, null=True, verbose_name="所属 VPC")
    #: 阿里云的 RouteTableType：System / Custom
    route_table_type = models.CharField(max_length=16, blank=True, null=True, verbose_name="路由表类型")
    description = models.TextField(blank=True, null=True, verbose_name="描述")
    resource_group_id = models.CharField(max_length=64, blank=True, null=True, verbose_name="资源组")
    creation_time = models.DateTimeField(blank=True, null=True, verbose_name="创建时间")

    routes = models.JSONField(blank=True, null=True, verbose_name="路由条目")
    vswitch_ids = models.JSONField(blank=True, null=True, verbose_name="绑定的交换机 ID")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "阿里云路由表"
        verbose_name_plural = verbose_name
        ordering = ("vpc_id", "route_table_id")

    def __str__(self):
        return f"{self.route_table_name or self.route_table_id}"
