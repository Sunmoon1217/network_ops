from django.urls import include, path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter(trailing_slash=True)

router.register(r"security-zones", views.SecurityZoneViewSet, basename="security-zone")
router.register(r"datacenters", views.DataCenterViewSet, basename="datacenter")
router.register(r"rooms", views.RoomViewSet, basename="room")
router.register(r"cabinets", views.CabinetViewSet, basename="cabinet")

router.register(r"vendors", views.VendorViewSet, basename="vendor")
router.register(r"device-models", views.DeviceModelViewSet, basename="device-model")
router.register(r"devices", views.DeviceViewSet, basename="device")
router.register(r"device-connections", views.DeviceConnectionViewSet, basename="device-connection")
router.register(r"device-groups", views.DeviceGroupViewSet, basename="device-group")
router.register(r"device-group-members", views.DeviceGroupMemberViewSet, basename="device-group-member")

router.register(r"topologies", views.TopologyViewSet, basename="topology")
router.register(r"subnet-usage-logs", views.SubnetUsageLogViewSet, basename="subnet-usage-log")

router.register(r"tags", views.TagViewSet, basename="tag")
router.register(r"subnets", views.SubnetViewSet, basename="subnet")
router.register(r"ip-addresses", views.IPAddressViewSet, basename="ip-address")

# 统一配置项体系（T1）
router.register(r"configuration-items", views.ConfigurationItemViewSet, basename="configuration-item")
router.register(r"physical-servers", views.PhysicalServerViewSet, basename="physical-server")
router.register(r"virtual-machines", views.VirtualMachineViewSet, basename="virtual-machine")
router.register(r"database-instances", views.DatabaseInstanceViewSet, basename="database-instance")
router.register(r"application-services", views.ApplicationServiceViewSet, basename="application-service")

# 统一关系表（T3）
router.register(r"ci-relationships", views.CIRelationshipViewSet, basename="ci-relationship")

# 软资产（T4）：只读，数据由 sync_soft_assets 归并产出
router.register(r"domain-assets", views.DomainAssetViewSet, basename="domain-asset")
router.register(r"load-balancer-services", views.LoadBalancerServiceViewSet, basename="load-balancer-service")

# 云资源缓存（只读）：VPC / VSwitch / 路由表，写入由 ingest 的同步命令负责
router.register(r"aliyun-vpcs", views.AliyunVPCViewSet, basename="aliyun-vpc")
router.register(r"aliyun-vswitches", views.AliyunVSwitchViewSet, basename="aliyun-vswitch")
router.register(r"aliyun-route-tables", views.AliyunVRouterTableViewSet, basename="aliyun-route-table")

# 只放资产域自己的资源：overview 在 analysis、Excel 导入在 ingest、配置行家族在 configs
urlpatterns = [
    path("assets/", include(router.urls)),
]
