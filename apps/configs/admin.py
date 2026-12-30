"""配置域 admin：配置行家族 26 个模型（含 ArpMac）、DeviceConfig 快照与云 SLB 配置行。

列表 / 搜索 / 筛选口径与 assets/admin.py 一致。
"""

import logging

from django.contrib import admin

from configs.models import (
    AddressBook,
    AliyunLbBackendServer,
    AliyunLbDefaultBackend,
    AliyunLbListener,
    AliyunLbRule,
    AliyunLbServerGroup,
    AliyunLoadBalancer,
    AliyunProfile,
    AliyunProtocol,
    ArpMac,
    ConfigChange,
    DeviceAccount,
    DeviceConfig,
    GtmDatacenter,
    GtmPool,
    GtmServer,
    GtmVServer,
    GtmWideip,
    Interface,
    LtmIRule,
    LtmPersist,
    LtmPool,
    LtmPoolMember,
    LtmProfile,
    LtmSNAT,
    LtmVirtualServer,
    NatRule,
    NtpConfig,
    Policy,
    Route,
    Service,
    SnmpConfig,
    SyslogConfig,
    Vlan,
    Vrf,
)

# 全库约 500 台设备：外键过滤器一律 RelatedOnly（与 assets/admin.py 同一口径）
DEVICE_FILTER = ("device", admin.RelatedOnlyFieldListFilter)

logger = logging.getLogger(__name__)


@admin.register(DeviceConfig)
class DeviceConfigAdmin(admin.ModelAdmin):
    # config_json 是整份解析结果的大 JSON，不进列表；详情页查看
    list_display = (
        "id",
        "device",
        "git_commit_hash",
        "parse_duration",
        "collected_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "collected_at")
    autocomplete_fields = ("device",)
    search_fields = ("device__hostname", "git_commit_hash")
    list_select_related = ("device",)
    list_per_page = 25
    date_hierarchy = "updated_at"

    def get_queryset(self, request):
        # 同 DeviceConfigViewSet.list：大 JSON 行不进 ORDER BY 排序缓冲，避免 Out of sort memory
        return super().get_queryset(request).defer("config_json")

    def save_model(self, request, obj, form, change):
        """新建快照后投递解析入库任务；编辑已有快照不重跑。"""
        super().save_model(request, obj, form, change)
        if change:
            return

        from configs.hooks import ingest_new_device_config

        try:
            ingest_new_device_config(obj)
        except Exception:
            logger.exception("DeviceConfig %s 解析任务投递失败", obj.pk)


@admin.register(ConfigChange)
class ConfigChangeAdmin(admin.ModelAdmin):
    list_display = ("id", "device", "model", "object_key", "action", "created_at")
    list_filter = (DEVICE_FILTER, "model", "action", "created_at")
    search_fields = ("model", "object_key", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"
    fields = ("device", "model", "object_key", "action", "changes", "created_at")
    readonly_fields = ("device", "model", "object_key", "action", "changes", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Vlan)
class VlanAdmin(admin.ModelAdmin):
    list_display = ("id", "device", "vid", "name", "description")
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "description", "device__hostname")
    list_select_related = ("device",)


@admin.register(Vrf)
class VrfAdmin(admin.ModelAdmin):
    # 时间列挪到行尾：名称 / RD 才是这页要先看到的
    list_display = (
        "id",
        "device",
        "name",
        "rd",
        "description",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "rd", "description", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(Interface)
class InterfaceAdmin(admin.ModelAdmin):
    # vlans 是 JSON 配置，不进列表；详情页查看
    list_display = (
        "id",
        "device",
        "interface",
        "description",
        "enabled",
        "mode",
        "vrf",
        "type",
        "combo_type",
        "ip_address",
        "subnet_mask",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "enabled", "created_at")
    autocomplete_fields = ("device", "vrf")
    search_fields = ("interface", "description", "ip_address", "device__hostname")
    list_select_related = ("device", "vrf")
    date_hierarchy = "created_at"


@admin.register(DeviceAccount)
class DeviceAccountAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "username",
        "auth_type",
        "privilege",
        "enabled",
        "description",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "enabled", "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("username", "description", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(SnmpConfig)
class SnmpConfigAdmin(admin.ModelAdmin):
    # 社区字符串（准口令）不进列表，详情页查看
    list_display = (
        "id",
        "device",
        "version",
        "port",
        "trap_enabled",
        "trap_server",
        "trap_port",
        "enabled",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "version", "trap_enabled", "enabled", "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("device__hostname", "trap_server")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(NtpConfig)
class NtpConfigAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "server1",
        "server2",
        "server3",
        "timezone",
        "sync_interval",
        "enabled",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "enabled", "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("server1", "server2", "server3", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(SyslogConfig)
class SyslogConfigAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "server1",
        "server2",
        "port",
        "facility",
        "level",
        "enabled",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "enabled", "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("server1", "server2", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(LtmVirtualServer)
class LtmVirtualServerAdmin(admin.ModelAdmin):
    # profiles / rules 是 JSON 列表，不进列表；详情页查看
    list_display = (
        "id",
        "device",
        "name",
        "vs_address",
        "vs_port",
        "mask",
        "protocol",
        "source",
        "snat_type",
        "pool",
        "snat_pool",
        "persist",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "vs_address", "pool", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(LtmPool)
class LtmPoolAdmin(admin.ModelAdmin):
    # monitors 是 JSON 列表，不进列表；详情页查看
    list_display = (
        "id",
        "device",
        "name",
        "mode",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(LtmPoolMember)
class LtmPoolMemberAdmin(admin.ModelAdmin):
    list_display = ("id", "device", "pool_name", "name", "address", "port", "created_at")
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "address", "pool_name", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(LtmProfile)
class LtmProfileAdmin(admin.ModelAdmin):
    # raw 是原始配置大 JSON，不进列表；详情页查看
    list_display = (
        "id",
        "device",
        "name",
        "type",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "type", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(LtmIRule)
class LtmIRuleAdmin(admin.ModelAdmin):
    # raw 同上，不进列表
    list_display = (
        "id",
        "device",
        "name",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(LtmSNAT)
class LtmSNATAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "name",
        "address",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "address", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(LtmPersist)
class LtmPersistAdmin(admin.ModelAdmin):
    # raw 同上，不进列表
    list_display = (
        "id",
        "device",
        "name",
        "type",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "type", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(GtmDatacenter)
class GtmDatacenterAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "name",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(GtmWideip)
class GtmWideipAdmin(admin.ModelAdmin):
    # pools 是 JSON 列表，不进列表；详情页查看
    list_display = (
        "id",
        "device",
        "name",
        "rtype",
        "lb_mode",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(GtmPool)
class GtmPoolAdmin(admin.ModelAdmin):
    # members / monitor 是 JSON 列表，不进列表；详情页查看
    list_display = (
        "id",
        "device",
        "enabled",
        "name",
        "lb_mode",
        "alternate_mode",
        "fallback_mode",
        "fallback_ip",
        "ttl",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "enabled", "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "fallback_ip", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(GtmServer)
class GtmServerAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "name",
        "datacenter",
        "server_type",
        "monitor",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "datacenter", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(GtmVServer)
class GtmVServerAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "server",
        "name",
        "ip_address",
        "port",
        "monitor",
        "created_at",
        "updated_at",
    )
    list_filter = (
        DEVICE_FILTER,
        ("server", admin.RelatedOnlyFieldListFilter),
        "created_at",
    )
    autocomplete_fields = ("device", "server")
    search_fields = ("name", "ip_address", "device__hostname", "server__name")
    list_select_related = ("device", "server")
    date_hierarchy = "created_at"


@admin.register(AddressBook)
class AddressBookAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "name",
        "address_type",
        "host",
        "ip_netmask",
        "ip_start",
        "ip_end",
        "parent",
        "description",
        "created_at",
        "updated_at",
    )
    list_filter = (
        DEVICE_FILTER,
        "address_type",
        ("parent", admin.RelatedOnlyFieldListFilter),
        "created_at",
    )
    autocomplete_fields = ("device", "parent")
    search_fields = ("name", "description", "host", "ip_start", "device__hostname")
    list_select_related = ("device", "parent")
    date_hierarchy = "created_at"


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "name",
        "protocol",
        "port",
        "port2",
        "description",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "protocol", "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("name", "description", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(Policy)
class PolicyAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "policy_id",
        "order",
        "name",
        "action",
        "enabled",
        "log",
        "description",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "action", "enabled", "log", "created_at")
    autocomplete_fields = ("device", "source_addresses", "destination_addresses", "services")
    search_fields = ("name", "policy_id", "description", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


@admin.register(NatRule)
class NatRuleAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "order",
        "name",
        "nat_type",
        "enabled",
        "translated_source",
        "translated_destination",
        "translated_service",
        "description",
        "created_at",
        "updated_at",
    )
    # translated_* 指向整个地址簿/服务表，过滤下拉动辄上千项，换成 nat_type 这个
    # 有限取值；要按具体地址找规则走搜索
    list_filter = (DEVICE_FILTER, "nat_type", "enabled", "created_at")
    autocomplete_fields = (
        "device",
        "source_addresses",
        "destination_addresses",
        "services",
        "translated_source",
        "translated_destination",
        "translated_service",
    )
    search_fields = ("name", "description", "device__hostname")
    list_select_related = ("device", "translated_source", "translated_destination", "translated_service")
    date_hierarchy = "created_at"


@admin.register(Route)
class RouteAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "vrf",
        "destination",
        "nexthop",
        "interface",
        "protocol",
        "metric",
        "enabled",
        "description",
        "created_at",
        "updated_at",
    )
    # device 继承自 ConfigBase，按设备圈路由是最常用入口
    list_filter = (DEVICE_FILTER, ("vrf", admin.RelatedOnlyFieldListFilter), "protocol", "enabled", "created_at")
    autocomplete_fields = ("device", "vrf")
    search_fields = ("destination", "nexthop", "interface", "description", "device__hostname")
    list_select_related = ("device", "vrf")
    date_hierarchy = "created_at"


@admin.register(ArpMac)
class ArpMacAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "vlan",
        "interface",
        "ip_address",
        "mac_address",
        "vendor",
        "arp_type",
        "learned_at",
        "status",
        "created_at",
        "updated_at",
    )
    list_filter = (DEVICE_FILTER, "arp_type", "status", "learned_at", "created_at")
    autocomplete_fields = ("device",)
    search_fields = ("ip_address", "mac_address", "interface", "vendor", "device__hostname")
    list_select_related = ("device",)
    date_hierarchy = "created_at"


# 云平台 SLB 配置行：大 JSON（health_check）不进列表
@admin.register(AliyunLoadBalancer)
class AliyunLoadBalancerAdmin(admin.ModelAdmin):
    list_display = ("load_balancer_id", "load_balancer_name", "load_balancer_status", "address", "address_type", "vpc_id", "region_id", "account", "resource_set", "environment")
    list_filter = ("load_balancer_status", "address_type", "network_type", "region_id", "account", "environment")
    search_fields = ("load_balancer_id", "load_balancer_name", "address", "vpc_id", "account")


@admin.register(AliyunLbListener)
class AliyunLbListenerAdmin(admin.ModelAdmin):
    # 协议参数（调度 / 健康检查 / TLS / ACL）在 AliyunProtocol，列表只看身份
    list_display = ("load_balancer", "port", "protocol", "status", "server_group_name", "backend_port")
    list_filter = ("protocol", "status", ("load_balancer", admin.RelatedOnlyFieldListFilter))
    autocomplete_fields = ("load_balancer",)
    search_fields = ("port", "protocol", "server_group_name", "load_balancer__load_balancer_id")
    list_select_related = ("load_balancer",)


@admin.register(AliyunProtocol)
class AliyunProtocolAdmin(admin.ModelAdmin):
    # health_check / payload 是大 JSON，不进列表
    list_display = ("listener", "protocol", "port", "scheduler", "sticky_session", "tls_cipher_policy_id", "acl_id")
    list_filter = ("protocol", "sticky_session", "acl_type", "acl_status")
    autocomplete_fields = ("listener",)
    search_fields = ("port", "scheduler", "tls_cipher_policy_id", "certificate_id", "acl_id")
    list_select_related = ("listener__load_balancer",)


@admin.register(AliyunProfile)
class AliyunProfileAdmin(admin.ModelAdmin):
    # 账号级清单：证书 / ACL 按账号采集（复合键 云/账号），不挂实例
    list_display = ("profile_id", "name", "profile_type", "account")
    list_filter = ("profile_type", "account")
    search_fields = ("profile_id", "name", "account")


@admin.register(AliyunLbServerGroup)
class AliyunLbServerGroupAdmin(admin.ModelAdmin):
    list_display = ("server_group_id", "name", "group_type", "load_balancer")
    list_filter = ("group_type", ("load_balancer", admin.RelatedOnlyFieldListFilter))
    autocomplete_fields = ("load_balancer",)
    search_fields = ("server_group_id", "name", "load_balancer__load_balancer_id")
    list_select_related = ("load_balancer",)


@admin.register(AliyunLbBackendServer)
class AliyunLbBackendServerAdmin(admin.ModelAdmin):
    list_display = ("server_id", "address", "port", "weight", "is_backup", "health_status", "server_type", "server_group")
    list_filter = ("is_backup", "health_status", "server_type", ("server_group", admin.RelatedOnlyFieldListFilter))
    autocomplete_fields = ("server_group",)
    search_fields = ("server_id", "address", "server_group__name")
    list_select_related = ("server_group",)


@admin.register(AliyunLbRule)
class AliyunLbRuleAdmin(admin.ModelAdmin):
    list_display = ("rule_id", "rule_name", "listener_port", "listener_protocol", "domain", "url", "server_group_id", "load_balancer")
    list_filter = ("listener_protocol", ("load_balancer", admin.RelatedOnlyFieldListFilter))
    autocomplete_fields = ("load_balancer",)
    search_fields = ("rule_id", "rule_name", "domain", "url", "server_group_id")


@admin.register(AliyunLbDefaultBackend)
class AliyunLbDefaultBackendAdmin(admin.ModelAdmin):
    # 默认后端服务器组：没挂组的监听直接打这组成员
    list_display = ("server_id", "address", "port", "weight", "server_type", "load_balancer")
    list_filter = ("server_type", ("load_balancer", admin.RelatedOnlyFieldListFilter))
    autocomplete_fields = ("load_balancer",)
    search_fields = ("server_id", "address", "load_balancer__load_balancer_id")
    list_select_related = ("load_balancer",)
