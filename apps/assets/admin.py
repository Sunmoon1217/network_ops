from django.contrib import admin, messages

from .models import (
    AccessCommand,
    AliyunVPC,
    AliyunVRouterTable,
    AliyunVSwitch,
    ApplicationService,
    AssetAccess,
    Cabinet,
    CIObjectLink,
    CIRelationship,
    ConfigurationItem,
    DatabaseInstance,
    DataCenter,
    Device,
    DeviceGroup,
    DeviceGroupMember,
    DeviceModel,
    DomainAsset,
    IPAddress,
    LoadBalancerService,
    PhysicalServer,
    Room,
    SecurityZone,
    ServerOwner,
    Subnet,
    SubnetUsageLog,
    Tag,
    Topology,
    Vendor,
    VirtualMachine,
)

# 全库约 500 台设备：外键过滤器一律 RelatedOnly，表单侧统一 autocomplete（可搜索）
DEVICE_FILTER = ("device", admin.RelatedOnlyFieldListFilter)


@admin.register(SecurityZone)
class SecurityZoneAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "name",
        "color",
        "description",
        "created_at",
        "updated_at",
    )
    list_filter = ("created_at",)
    search_fields = ("name", "description")
    date_hierarchy = "created_at"


@admin.register(DataCenter)
class DataCenterAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "name",
        "address",
        "contact",
        "phone",
        "remark",
        "created_at",
        "updated_at",
    )
    list_filter = ("created_at",)
    search_fields = ("name", "address", "contact", "remark")
    date_hierarchy = "created_at"


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "name",
        "datacenter",
        "contact",
        "remark",
        "created_at",
        "updated_at",
    )
    list_filter = (("datacenter", admin.RelatedOnlyFieldListFilter), "created_at")
    search_fields = ("name", "contact", "remark")
    list_select_related = ("datacenter",)
    date_hierarchy = "created_at"


@admin.register(Cabinet)
class CabinetAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "name",
        "row",
        "room",
        "total_u",
        "power_capacity",
        "status",
        "remark",
        "created_at",
        "updated_at",
    )
    list_filter = ("status", ("room", admin.RelatedOnlyFieldListFilter), "created_at")
    autocomplete_fields = ("room",)
    search_fields = ("name", "row", "remark")
    list_select_related = ("room",)
    date_hierarchy = "created_at"


@admin.register(Vendor)
class VendorAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "name_en", "abbr")
    search_fields = ("name", "name_en", "abbr")


@admin.register(DeviceModel)
class DeviceModelAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "vendor")
    list_filter = (("vendor", admin.RelatedOnlyFieldListFilter),)
    search_fields = ("name",)
    list_select_related = ("vendor",)


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "hostname",
        "device_model",
        "device_type",
        "idc",
        "cabinet",
        "security_zone",
        "u_position",
        "height",
        "remark",
        "created_at",
        "updated_at",
    )
    list_filter = (
        "device_type",
        ("idc", admin.RelatedOnlyFieldListFilter),
        ("security_zone", admin.RelatedOnlyFieldListFilter),
        "created_at",
    )
    autocomplete_fields = ("device_model", "idc", "cabinet", "security_zone")
    search_fields = ("hostname", "remark")
    list_select_related = ("device_model", "idc", "cabinet", "security_zone")
    date_hierarchy = "created_at"
    actions = ("register_selected_to_ci",)

    @admin.action(description="登记选中设备进 CI 主表")
    def register_selected_to_ci(self, request, queryset):
        """批量补登记（幂等）：信号覆盖不到的 bulk / 修复路径从这里走。"""
        from assets.services.access import ensure_ci_for_device

        for device in queryset:
            ensure_ci_for_device(device)
        self.message_user(request, f"已登记 {queryset.count()} 台设备进 CI 主表", level=messages.SUCCESS)


class AccessCommandInline(admin.TabularInline):
    model = AccessCommand
    extra = 0
    fields = ("name", "commands", "remark", "sort_order", "enabled")


@admin.register(AssetAccess)
class AssetAccessAdmin(admin.ModelAdmin):
    # 明文密码 / Token / 私钥不进列表，只在详情页查看 / 编辑
    list_display = (
        "id",
        "ci",
        "access_type",
        "purpose",
        "address",
        "port",
        "driver",
        "auth_type",
        "username",
        "timeout",
        "enabled",
        "updated_at",
    )
    inlines = (AccessCommandInline,)
    list_filter = ("access_type", "purpose", "auth_type", "enabled", "created_at")
    autocomplete_fields = ("ci",)
    search_fields = ("ci__ci_id", "ci__name", "address", "username", "remark")
    list_select_related = ("ci",)
    date_hierarchy = "created_at"


@admin.register(AccessCommand)
class AccessCommandAdmin(admin.ModelAdmin):
    list_display = ("id", "access", "name", "sort_order", "enabled", "updated_at")
    list_filter = ("enabled", "access__access_type", "created_at")
    autocomplete_fields = ("access",)
    search_fields = ("name", "access__ci__ci_id", "access__ci__name", "remark")
    list_select_related = ("access", "access__ci")
    ordering = ("access", "sort_order", "id")


class DeviceGroupMemberInline(admin.TabularInline):
    model = DeviceGroupMember
    extra = 1
    autocomplete_fields = ("device",)
    readonly_fields = ("created_at",)


@admin.register(DeviceGroup)
class DeviceGroupAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "group_type", "description", "created_at")
    list_filter = ("group_type", "created_at")
    search_fields = ("name", "description")
    date_hierarchy = "created_at"
    inlines = (DeviceGroupMemberInline,)


@admin.register(DeviceGroupMember)
class DeviceGroupMemberAdmin(admin.ModelAdmin):
    list_display = ("id", "group", "device", "device_role", "created_at")
    list_filter = (
        ("group", admin.RelatedOnlyFieldListFilter),
        "device_role",
        "created_at",
    )
    autocomplete_fields = ("group", "device")
    search_fields = ("group__name", "device__hostname")
    list_select_related = ("group", "device")


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "color", "created_at")
    list_filter = ("created_at",)
    search_fields = ("name",)
    date_hierarchy = "created_at"


@admin.register(Subnet)
class SubnetAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "network",
        "parent",
        "gateway",
        "vlan",
        "datacenter",
        "security_zone",
        "vrf",
        "description",
        "created_at",
        "updated_at",
    )
    list_filter = (
        ("parent", admin.RelatedOnlyFieldListFilter),
        ("datacenter", admin.RelatedOnlyFieldListFilter),
        ("security_zone", admin.RelatedOnlyFieldListFilter),
        "created_at",
    )
    autocomplete_fields = ("parent", "datacenter", "security_zone", "tags")
    search_fields = ("network", "gateway", "vlan", "description")
    list_select_related = ("parent", "datacenter", "security_zone")
    date_hierarchy = "created_at"


@admin.register(IPAddress)
class IPAddressAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "ip_address",
        "subnet",
        "security_zone",
        "status",
        "device",
        "interface",
        "description",
        "created_at",
        "updated_at",
    )
    list_filter = (
        "status",
        ("subnet", admin.RelatedOnlyFieldListFilter),
        ("security_zone", admin.RelatedOnlyFieldListFilter),
        DEVICE_FILTER,
        "created_at",
    )
    autocomplete_fields = ("subnet", "security_zone", "device")
    search_fields = ("ip_address", "interface", "description", "device__hostname")
    list_select_related = ("subnet", "security_zone", "device")
    date_hierarchy = "created_at"


@admin.register(Topology)
class TopologyAdmin(admin.ModelAdmin):
    # graph_data 是整张图的大 JSON，不进列表；详情页查看
    list_display = (
        "id",
        "name",
        "description",
        "is_default",
        "created_at",
        "updated_at",
    )
    list_filter = ("is_default", "created_at")
    search_fields = ("name", "description")
    date_hierarchy = "created_at"


@admin.register(SubnetUsageLog)
class SubnetUsageLogAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "subnet",
        "total_ips",
        "used_ips",
        "utilization",
        "recorded_at",
    )
    list_filter = (("subnet", admin.RelatedOnlyFieldListFilter), "recorded_at")
    autocomplete_fields = ("subnet",)
    search_fields = ("subnet__network",)
    list_select_related = ("subnet",)


@admin.register(ServerOwner)
class ServerOwnerAdmin(admin.ModelAdmin):
    list_display = ("id", "ip", "hostname", "owner", "status", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("ip", "hostname", "owner")
    date_hierarchy = "created_at"


# 统一配置项体系（T1）：ci_id 只读
@admin.register(ConfigurationItem)
class ConfigurationItemAdmin(admin.ModelAdmin):
    list_display = ("id", "ci_id", "asset_kind", "ci_type", "name", "owner", "applicant", "monitor_status", "created_at")
    list_filter = ("asset_kind", "ci_type", "created_at")
    search_fields = ("ci_id", "name", "description", "owner", "applicant")
    readonly_fields = ("ci_id", "asset_kind", "created_at", "updated_at")
    date_hierarchy = "created_at"


@admin.register(PhysicalServer)
class PhysicalServerAdmin(admin.ModelAdmin):
    list_display = ("id", "ci", "hostname", "cpu_cores", "memory_gb")
    search_fields = ("hostname", "serial_number", "ci__ci_id", "ci__name")
    list_select_related = ("ci",)
    autocomplete_fields = ("ci",)


@admin.register(VirtualMachine)
class VirtualMachineAdmin(admin.ModelAdmin):
    list_display = ("id", "ci", "hostname", "vcpu", "memory_gb", "host_name")
    search_fields = ("hostname", "host_name", "ci__ci_id", "ci__name")
    list_select_related = ("ci",)
    autocomplete_fields = ("ci",)


@admin.register(DatabaseInstance)
class DatabaseInstanceAdmin(admin.ModelAdmin):
    list_display = ("id", "ci", "engine", "version", "port", "host_name")
    search_fields = ("engine", "version", "host_name", "ci__ci_id", "ci__name")
    list_select_related = ("ci",)
    autocomplete_fields = ("ci",)


@admin.register(ApplicationService)
class ApplicationServiceAdmin(admin.ModelAdmin):
    list_display = ("id", "ci", "service_type", "port", "url_path")
    search_fields = ("service_type", "url_path", "ci__ci_id", "ci__name")
    list_select_related = ("ci",)
    autocomplete_fields = ("ci",)


# 统一关系表（T3）：两端是 ci_id 字符串，不是外键
@admin.register(CIRelationship)
class CIRelationshipAdmin(admin.ModelAdmin):
    list_display = ("id", "src_ci_id", "relation_type", "dst_ci_id", "created_at")
    list_filter = ("relation_type", "created_at")
    search_fields = ("src_ci_id", "dst_ci_id")
    date_hierarchy = "created_at"


# 软资产（T4）：归并产物，写入走 sync_soft_assets，admin 只用于查看
@admin.register(DomainAsset)
class DomainAssetAdmin(admin.ModelAdmin):
    list_display = ("id", "fqdn", "rtype", "scope", "environment", "ttl", "lb_mode", "inconsistent", "ci")
    list_filter = ("inconsistent", "scope", "environment")
    search_fields = ("fqdn", "ci__ci_id")
    list_select_related = ("ci",)
    autocomplete_fields = ("ci",)


@admin.register(LoadBalancerService)
class LoadBalancerServiceAdmin(admin.ModelAdmin):
    list_display = ("id", "asset_key", "vip", "port", "protocol", "environment", "members", "status", "inconsistent", "ci")
    list_filter = ("inconsistent", "status", "environment")
    search_fields = ("asset_key", "vip", "ci__ci_id")
    list_select_related = ("ci",)
    autocomplete_fields = ("ci",)


# 存量资产登记（T4）：映射只由 register_assets 维护，admin 只用于核对
@admin.register(CIObjectLink)
class CIObjectLinkAdmin(admin.ModelAdmin):
    list_display = ("id", "source_type", "source_id", "ci")
    list_filter = ("source_type",)
    search_fields = ("ci__ci_id", "ci__name")
    list_select_related = ("ci",)
    autocomplete_fields = ("ci",)
    readonly_fields = ("ci", "source_type", "source_id", "created_at", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# 云资源缓存（外部事实副本，可整表重建）：只读展示，写入由 ingest 的同步命令负责
@admin.register(AliyunVPC)
class AliyunVPCAdmin(admin.ModelAdmin):
    # 各类 ID 列表是大 JSON，不进列表
    list_display = ("vpc_id", "vpc_name", "cidr_block", "region_id", "status", "creation_time")
    list_filter = ("status", "region_id")
    search_fields = ("vpc_id", "vpc_name", "cidr_block")


@admin.register(AliyunVSwitch)
class AliyunVSwitchAdmin(admin.ModelAdmin):
    list_display = ("vswitch_id", "vswitch_name", "vpc_id", "cidr_block", "zone_id", "available_ip_address_count", "status")
    list_filter = ("status", "zone_id")
    search_fields = ("vswitch_id", "vswitch_name", "vpc_id", "cidr_block")


@admin.register(AliyunVRouterTable)
class AliyunVRouterTableAdmin(admin.ModelAdmin):
    # routes / vswitch_ids 是大 JSON，不进列表
    list_display = ("route_table_id", "route_table_name", "vpc_id", "vrouter_id", "route_table_type", "creation_time")
    list_filter = ("route_table_type", "vpc_id")
    search_fields = ("route_table_id", "route_table_name", "vpc_id", "vrouter_id")
