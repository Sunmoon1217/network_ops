"""资产序列化器（API 视图与解析入库共用）。

各序列化器只写自己特有的展示字段；通用 ``Meta`` 由 ``@model`` 注入，见 ``base.py``。
"""

from rest_framework import serializers

from assets import models
from assets.services.access import primary_address

from .base import DeviceRelatedSerializer, ParentClass, model


@model(model=models.SecurityZone)
class SecurityZoneSerializer(ParentClass):
    pass


@model(model=models.DataCenter)
class DataCenterSerializer(ParentClass):
    room_count = serializers.IntegerField(source="rooms.count", read_only=True)

    cabinet_count = serializers.SerializerMethodField()

    def get_cabinet_count(self, obj) -> int:
        return models.Cabinet.objects.filter(room__datacenter=obj).count()


@model(model=models.Room)
class RoomSerializer(ParentClass):
    datacenter_name = serializers.CharField(source="datacenter.name", read_only=True)

    cabinet_count = serializers.IntegerField(source="cabinets.count", read_only=True)


@model(model=models.Cabinet)
class CabinetSerializer(ParentClass):
    room_name = serializers.CharField(source="room.name", read_only=True)

    datacenter_name = serializers.CharField(source="room.datacenter.name", read_only=True)


@model(model=models.Vendor)
class VendorSerializer(ParentClass):
    model_count = serializers.IntegerField(source="device_models.count", read_only=True)


@model(model=models.DeviceModel)
class DeviceModelSerializer(ParentClass):
    vendor_name = serializers.CharField(source="vendor.name", read_only=True)


@model(model=models.DeviceGroup)
class DeviceGroupSerializer(ParentClass):
    member_count = serializers.SerializerMethodField()

    group_type_display = serializers.SerializerMethodField()

    def get_member_count(self, obj) -> int:
        # 配合 viewset 的 prefetch_related("members")，这里不会额外查库
        return len(obj.members.all())

    def get_group_type_display(self, obj) -> str:
        """组类型的中文名；MCP 工具按序列化器口径取字段，缺它会只剩 ``ha`` 这类内部值。"""
        return obj.get_group_type_display() or ""


@model(model=models.DeviceGroupMember)
class DeviceGroupMemberSerializer(DeviceRelatedSerializer):
    group_name = serializers.CharField(source="group.name", read_only=True, default="")

    group_type = serializers.CharField(source="group.group_type", read_only=True, default="")


@model(model=models.Device)
class DeviceSerializer(ParentClass):
    idc_name = serializers.CharField(source="idc.name", read_only=True, default="")

    cabinet_name = serializers.CharField(source="cabinet", read_only=True, default="")

    room_name = serializers.CharField(source="cabinet.room.name", read_only=True, default="")

    # 位置二态：已上架（cabinet 非空）给机柜链，未上架给存储位置
    racked = serializers.BooleanField(read_only=True)

    location_display = serializers.CharField(read_only=True)

    security_zone_name = serializers.CharField(source="security_zone", read_only=True, default="")

    device_model_name = serializers.CharField(source="device_model", read_only=True, default="")

    device_type_display = serializers.SerializerMethodField()

    #: 管理地址来自 ``AssetAccess``，不落 Device 表；列表查询用标注避免 N+1
    management_address = serializers.SerializerMethodField()

    def get_device_type_display(self, obj):
        return obj.get_device_type_display() or ""

    def get_management_address(self, obj) -> str:
        annotated = getattr(obj, "management_address", None)
        if annotated is not None:
            return annotated
        return primary_address(obj)


@model(model=models.Tag)
class TagSerializer(ParentClass):
    subnet_count = serializers.IntegerField(source="subnets.count", read_only=True)


@model(model=models.Subnet)
class SubnetSerializer(ParentClass):
    tag_names = serializers.SerializerMethodField()

    ip_count = serializers.IntegerField(source="ip_addresses.count", read_only=True)

    total_ips = serializers.IntegerField(read_only=True)

    used_ips = serializers.IntegerField(read_only=True)

    utilization = serializers.FloatField(read_only=True)

    def get_tag_names(self, obj):
        return list(obj.tags.values_list("name", flat=True))


@model(model=models.IPAddress)
class IPAddressSerializer(DeviceRelatedSerializer):
    subnet_network = serializers.CharField(source="subnet.network", read_only=True, default="")

    security_zone_name = serializers.CharField(source="security_zone.name", read_only=True, default="")


@model(model=models.Topology)
class TopologySerializer(ParentClass):
    pass


@model(model=models.SubnetUsageLog)
class SubnetUsageLogSerializer(ParentClass):
    subnet_network = serializers.CharField(source="subnet.network", read_only=True, default="")


@model(model=models.ServerOwner)
class ServerOwnerSerializer(ParentClass):
    pass


# 统一配置项体系（T1）：现阶段只做信息录入与查询，不做生命周期管理


@model(model=models.ConfigurationItem)
class ConfigurationItemSerializer(ParentClass):
    ci_type_display = serializers.CharField(source="get_ci_type_display", read_only=True)

    class Meta:
        model = models.ConfigurationItem
        fields = (
            "id",
            "ci_id",
            "ci_type",
            "ci_type_display",
            "asset_kind",
            "name",
            "description",
            "tags",
            "monitor_status",
            "owner",
            "applicant",
            "created_at",
            "updated_at",
        )
        # ci_id 由服务端生成且不可变；monitor_status 是 T15 状态回写的预留字段；
        # asset_kind 由 save() 按 ci_type 派生；owner / applicant 按 KIND_ATTRS 启用，
        # 写入对侧会被模型清空
        read_only_fields = ("id", "ci_id", "asset_kind", "monitor_status", "created_at", "updated_at")


class CIExtensionSerializerMixin:
    """扩展模型录入校验：所属 CI 的 ci_type 必须匹配。

    不在这里挡住，就会落到模型 ``save()`` 抛 ValueError，DRF 不认识它、直接变 500。
    """

    EXPECTED_CI_TYPE = ""

    def validate(self, attrs: dict) -> dict:
        ci = attrs.get("ci")
        if ci is not None and ci.ci_type != self.EXPECTED_CI_TYPE:
            raise serializers.ValidationError({"ci": f"配置项类型须为 {self.EXPECTED_CI_TYPE}，当前为 {ci.ci_type}"})
        return attrs


@model(model=models.PhysicalServer)
class PhysicalServerSerializer(CIExtensionSerializerMixin, ParentClass):
    EXPECTED_CI_TYPE = models.CIType.PHYSICAL_SERVER

    # 位置二态：已上架（cabinet 非空）给机柜链，未上架给存储位置
    racked = serializers.BooleanField(read_only=True)

    location_display = serializers.CharField(read_only=True)


@model(model=models.VirtualMachine)
class VirtualMachineSerializer(CIExtensionSerializerMixin, ParentClass):
    EXPECTED_CI_TYPE = models.CIType.VIRTUAL_MACHINE


@model(model=models.DatabaseInstance)
class DatabaseInstanceSerializer(CIExtensionSerializerMixin, ParentClass):
    EXPECTED_CI_TYPE = models.CIType.DATABASE_INSTANCE


@model(model=models.ApplicationService)
class ApplicationServiceSerializer(CIExtensionSerializerMixin, ParentClass):
    EXPECTED_CI_TYPE = models.CIType.APPLICATION_SERVICE


# 统一关系表（T3）：只登记直接关系，两端 ci_id 的存在性与自环在录入时校验


@model(model=models.CIRelationship)
class CIRelationshipSerializer(ParentClass):
    relation_type_display = serializers.CharField(source="get_relation_type_display", read_only=True)

    class Meta:
        model = models.CIRelationship
        fields = ("id", "src_ci_id", "dst_ci_id", "relation_type", "relation_type_display", "created_at", "updated_at")
        read_only_fields = ("id", "created_at", "updated_at")

    def validate(self, attrs: dict) -> dict:
        src = attrs.get("src_ci_id", getattr(self.instance, "src_ci_id", None))
        dst = attrs.get("dst_ci_id", getattr(self.instance, "dst_ci_id", None))
        if src and dst and src == dst:
            raise serializers.ValidationError({"dst_ci_id": "关系两端不能是同一个 CI"})
        wanted = {value for value in (src, dst) if value}
        known = set(models.ConfigurationItem.objects.filter(ci_id__in=wanted).values_list("ci_id", flat=True))
        for field, value in (("src_ci_id", src), ("dst_ci_id", dst)):
            if value and value not in known:
                raise serializers.ValidationError({field: f"CI 标识 {value} 不存在"})
        return attrs


# 软资产归并（T4）：只读，写入只由归并链路负责


@model(model=models.DomainAsset)
class DomainAssetSerializer(ParentClass):
    ci_id = serializers.CharField(source="ci.ci_id", read_only=True)
    name = serializers.CharField(source="ci.name", read_only=True)

    class Meta:
        model = models.DomainAsset
        fields = (
            "id",
            "ci_id",
            "name",
            "fqdn",
            "rtype",
            "scope",
            "environment",
            "ttl",
            "lb_mode",
            "pools",
            "fallback_ips",
            "vips",
            "devices",
            "inconsistent",
            "conflict_fields",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


@model(model=models.LoadBalancerService)
class LoadBalancerServiceSerializer(ParentClass):
    ci_id = serializers.CharField(source="ci.ci_id", read_only=True)
    name = serializers.CharField(source="ci.name", read_only=True)

    class Meta:
        model = models.LoadBalancerService
        fields = (
            "id",
            "ci_id",
            "name",
            "asset_key",
            "vip",
            "port",
            "protocol",
            "environment",
            "pools",
            "members",
            "profiles",
            "rules",
            "devices",
            "status",
            "inconsistent",
            "conflict_fields",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


def _format_address_entry(entry) -> str:
    """地址簿条目的展示串：优先按类型拼出地址内容，再带上名字（若有且不同）。

    - host → 域名本身；range → ``起始-结束``；subnet → ``地址/前缀``（单 IP 只显示地址）
    - addressbook 引用没有自己的地址字段，只有名字，直接显示名字
    """
    prefix = str(entry.ip_netmask or "").strip()
    if entry.address_type == "host":
        content = str(entry.host or "")
    elif entry.address_type == "range" and entry.ip_start and entry.ip_end:
        content = f"{entry.ip_start}-{entry.ip_end}"
    elif entry.ip_start:
        is_single = (not entry.ip_end or entry.ip_end == entry.ip_start) and prefix in ("", "32", "128")
        if is_single:
            content = str(entry.ip_start)
        elif prefix:
            content = f"{entry.ip_start}/{prefix}"
        else:
            content = f"{entry.ip_start}-{entry.ip_end}"
    else:
        content = ""
    name = (entry.name or "").strip()
    if content and name and name != content:
        return f"{name}({content})"
    return name or content


def _format_service_entry(entry) -> str:
    """服务条目的展示串：``协议/端口``（带结束端口时是 ``协议/起-止``）。

    占位服务（配置里只有服务名、没有定义段）直接显示服务名，不显示占位的 ``any``；
    协议/端口归一委托 ``netops.utils.ports.service_label``，空时回退名字。
    """
    from netops.utils.ports import service_label

    if getattr(entry, "placeholder", False) and entry.name:
        return entry.name
    label = service_label(entry.protocol, entry.port, entry.port2)
    return label or entry.name


# 云资源缓存（外部事实副本，只读；写入由 ingest 的同步命令负责）
@model(model=models.AliyunVPC)
class AliyunVPCSerializer(ParentClass):
    pass


@model(model=models.AliyunVSwitch)
class AliyunVSwitchSerializer(ParentClass):
    pass


@model(model=models.AliyunVRouterTable)
class AliyunVRouterTableSerializer(ParentClass):
    pass
