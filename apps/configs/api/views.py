"""配置域 ViewSet（从 assets/api/views.py 迁入）。

URL 前缀 ``/api/configs/``（与 app 同名）：`DeviceConfigViewSet` 的堆叠组归属解析
随 `resolve_config_owner` 归本域。
"""

from rest_framework import status as http_status
from rest_framework import viewsets
from rest_framework.decorators import api_view
from rest_framework.response import Response

from assets.models import Device, DomainAsset, LoadBalancerService
from configs.config_owner import resolve_config_owner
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
from configs.serializers.config import (
    AddressBookSerializer,
    AliyunLbBackendServerSerializer,
    AliyunLbDefaultBackendSerializer,
    AliyunLbListenerSerializer,
    AliyunLbRuleSerializer,
    AliyunLbServerGroupSerializer,
    AliyunLoadBalancerSerializer,
    AliyunProfileSerializer,
    AliyunProtocolSerializer,
    ArpMacSerializer,
    DeviceAccountSerializer,
    DeviceConfigListSerializer,
    DeviceConfigSerializer,
    GtmDatacenterSerializer,
    GtmPoolSerializer,
    GtmServerSerializer,
    GtmVServerSerializer,
    GtmWideipSerializer,
    InterfaceSerializer,
    LtmIRuleSerializer,
    LtmPersistSerializer,
    LtmPoolMemberSerializer,
    LtmPoolSerializer,
    LtmProfileSerializer,
    LtmSNATSerializer,
    LtmVirtualServerSerializer,
    NatRuleSerializer,
    NtpConfigSerializer,
    PolicySerializer,
    RouteSerializer,
    ServiceSerializer,
    SnmpConfigSerializer,
    SyslogConfigSerializer,
    VlanSerializer,
    VrfSerializer,
)
from configs.services.asset_evidence import domain_evidence, lb_service_evidence


class DeviceConfigViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = DeviceConfig.objects.select_related("device").all()
    serializer_class = DeviceConfigSerializer
    ordering_fields = ("collected_at",)

    def get_serializer_class(self):
        # 列表用轻量版（不带 config_json），详情才返回全量解析结果
        if self.action == "list":
            return DeviceConfigListSerializer
        return DeviceConfigSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        # 列表序列化器不输出 config_json，延迟加载避免大 JSON 行进 ORDER BY 排序缓冲
        # （MySQL 会把整行放入 filesort 缓冲，报 Out of sort memory）；详情按 pk 取全量不受影响
        if self.action == "list":
            qs = qs.defer("config_json")
        device_id = self.request.query_params.get("device")
        if device_id:
            # 堆叠组备机没有自己的配置记录，查询统一回退到组内主设备
            device = Device.objects.filter(pk=device_id).first()
            if device:
                qs = qs.filter(device_id=resolve_config_owner(device).pk)
            else:
                qs = qs.filter(device_id=device_id)
        return qs


class VlanViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Vlan.objects.select_related("device").all()
    serializer_class = VlanSerializer
    search_fields = ("name", "vid", "description", "device__hostname")
    ordering_fields = ("vid", "name")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class VrfViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Vrf.objects.select_related("device").all()
    serializer_class = VrfSerializer
    search_fields = ("name", "device__hostname")
    ordering_fields = ("name", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class InterfaceViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Interface.objects.select_related("device", "vrf").all()
    serializer_class = InterfaceSerializer
    search_fields = ("interface", "device__hostname", "ip_address")
    ordering_fields = ("interface", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        mode = self.request.query_params.get("mode")
        if mode:
            qs = qs.filter(mode=mode)
        return qs


class DeviceAccountViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = DeviceAccount.objects.select_related("device").all()
    serializer_class = DeviceAccountSerializer
    search_fields = ("username", "description", "device__hostname")
    ordering_fields = ("username", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class SnmpConfigViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SnmpConfig.objects.select_related("device").all()
    serializer_class = SnmpConfigSerializer
    ordering_fields = ("created_at",)


class NtpConfigViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = NtpConfig.objects.select_related("device").all()
    serializer_class = NtpConfigSerializer
    ordering_fields = ("created_at",)


class SyslogConfigViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SyslogConfig.objects.select_related("device").all()
    serializer_class = SyslogConfigSerializer
    ordering_fields = ("created_at",)


class LtmVirtualServerViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LtmVirtualServer.objects.select_related("device").all()
    serializer_class = LtmVirtualServerSerializer
    search_fields = ("name", "vs_address", "vs_port", "pool", "device__hostname")
    ordering_fields = ("name", "device__hostname", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class LtmPoolViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LtmPool.objects.select_related("device").all()
    serializer_class = LtmPoolSerializer
    search_fields = ("name", "mode", "device__hostname")
    ordering_fields = ("name", "device__hostname", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class LtmPoolMemberViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LtmPoolMember.objects.select_related("device").all()
    serializer_class = LtmPoolMemberSerializer
    search_fields = ("name", "address", "pool_name", "device__hostname")
    ordering_fields = ("name", "pool_name", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class LtmProfileViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LtmProfile.objects.select_related("device").all()
    serializer_class = LtmProfileSerializer
    search_fields = ("name", "device__hostname")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class LtmIRuleViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LtmIRule.objects.select_related("device").all()
    serializer_class = LtmIRuleSerializer
    search_fields = ("name", "device__hostname")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class LtmSNATViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LtmSNAT.objects.select_related("device").all()
    serializer_class = LtmSNATSerializer
    search_fields = ("name", "device__hostname")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class LtmPersistViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LtmPersist.objects.select_related("device").all()
    serializer_class = LtmPersistSerializer
    search_fields = ("name", "device__hostname")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class GtmDatacenterViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = GtmDatacenter.objects.select_related("device").all()
    serializer_class = GtmDatacenterSerializer
    search_fields = ("name", "device__hostname")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class GtmWideipViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = GtmWideip.objects.select_related("device").all()
    serializer_class = GtmWideipSerializer
    search_fields = ("name", "rtype", "lb_mode", "device__hostname")
    ordering_fields = ("name", "device__hostname", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class GtmPoolViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = GtmPool.objects.select_related("device").all()
    serializer_class = GtmPoolSerializer
    search_fields = ("name", "lb_mode", "fallback_ip", "device__hostname")
    ordering_fields = ("name", "device__hostname", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class GtmServerViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = GtmServer.objects.select_related("device").all()
    serializer_class = GtmServerSerializer
    search_fields = ("name", "datacenter", "device__hostname")
    ordering_fields = ("name", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class GtmVServerViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = GtmVServer.objects.select_related("device", "server").all()
    serializer_class = GtmVServerSerializer
    search_fields = ("name", "ip_address", "server__name", "device__hostname")
    ordering_fields = ("name", "port", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        server_id = self.request.query_params.get("server")
        if server_id:
            qs = qs.filter(server_id=server_id)
        return qs


class AddressBookViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AddressBook.objects.select_related("device", "parent").all()
    serializer_class = AddressBookSerializer
    search_fields = ("name", "host", "device__hostname")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class ServiceViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Service.objects.select_related("device").all()
    serializer_class = ServiceSerializer
    search_fields = ("name", "protocol")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class PolicyViewSet(viewsets.ReadOnlyModelViewSet):
    # 列表要展示源/目的地址（AddressBook）与端口（Service），三个 M2M 用 prefetch
    # 一次取回，避免逐行查询（N+1）
    queryset = Policy.objects.select_related("device").prefetch_related("source_addresses", "destination_addresses", "services").all()
    serializer_class = PolicySerializer
    search_fields = (
        "name",
        "policy_id",
        "device__hostname",
        "source_addresses__name",
        "source_addresses__host",
        "source_addresses__ip_start",
        "source_addresses__ip_end",
        "destination_addresses__name",
        "destination_addresses__host",
        "destination_addresses__ip_start",
        "destination_addresses__ip_end",
        "services__name",
        "services__protocol",
        "services__port",
        "services__port2",
    )
    ordering_fields = ("order", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        # 源地址 / 目的地址 / 服务端口分开过滤（与访问流同一组参数名，子串匹配）
        src = (self.request.query_params.get("src") or "").strip()
        dst = (self.request.query_params.get("dst") or "").strip()
        service = (self.request.query_params.get("service") or "").strip()
        if src:
            qs = qs.filter(self._address_q("source_addresses", src))
        if dst:
            qs = qs.filter(self._address_q("destination_addresses", dst))
        if service:
            qs = qs.filter(self._service_q(service))
        if src or dst or service:
            # M2M 逐条命中会产生重复策略行
            qs = qs.distinct()
        return qs

    @staticmethod
    def _address_q(field: str, term: str):
        """地址簿按名称 / 域名 / 起止 IP 子串匹配；`ip/前缀` 与 `name(内容)` 展示串拆开同时匹配。"""
        from django.db.models import Q

        candidates = [term]
        if "(" in term and term.endswith(")"):
            inner = term[term.index("(") + 1 : -1].strip()
            if inner:
                candidates.append(inner)
        q = Q()
        for item in candidates:
            q |= (
                Q(**{f"{field}__name__icontains": item})
                | Q(**{f"{field}__host__icontains": item})
                | Q(**{f"{field}__ip_start__icontains": item})
                | Q(**{f"{field}__ip_end__icontains": item})
            )
            if "/" in item:
                ip, _, prefix = item.partition("/")
                if ip and prefix.isdigit():
                    q |= Q(**{f"{field}__ip_start__icontains": ip, f"{field}__ip_netmask": prefix})
        return q

    @staticmethod
    def _service_q(term: str):
        """服务按名称 / 协议 / 起止端口子串匹配；`协议/端口` 展示串拆开同时匹配。"""
        from django.db.models import Q

        q = Q(services__name__icontains=term) | Q(services__protocol__icontains=term) | Q(services__port__icontains=term) | Q(services__port2__icontains=term)
        if "/" in term:
            proto, _, port = term.partition("/")
            if proto and port:
                q |= Q(services__protocol__icontains=proto, services__port__icontains=port)
                start, sep, end = port.partition("-")
                if sep and start and end:
                    q |= Q(services__protocol__icontains=proto, services__port__icontains=start, services__port2__icontains=end)
        return q


class NatRuleViewSet(viewsets.ReadOnlyModelViewSet):
    # 列表展示匹配侧 M2M 与转换侧 FK 的地址 / 服务，一次取回避免逐行查询（N+1）
    queryset = (
        NatRule.objects.select_related("device", "translated_source", "translated_destination", "translated_service")
        .prefetch_related("source_addresses", "destination_addresses", "services")
        .all()
    )
    serializer_class = NatRuleSerializer
    search_fields = ("name", "source_addresses__name", "destination_addresses__name", "device__hostname")
    ordering_fields = ("order", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        return qs


class RouteViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Route.objects.select_related("vrf", "vrf__device").all()
    serializer_class = RouteSerializer
    search_fields = ("destination", "nexthop", "vrf__name", "vrf__device__hostname")
    ordering_fields = ("destination", "protocol", "metric")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(vrf__device_id=device_id)
        protocol = self.request.query_params.get("protocol")
        if protocol:
            qs = qs.filter(protocol=protocol)
        return qs


class ArpMacViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ArpMac.objects.select_related("device").all()
    serializer_class = ArpMacSerializer
    search_fields = ("ip_address", "mac_address", "device__hostname", "interface", "vendor")
    ordering_fields = ("ip_address", "mac_address", "vlan", "learned_at", "updated_at")

    def get_queryset(self):
        qs = super().get_queryset()
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        vlan = self.request.query_params.get("vlan")
        if vlan:
            qs = qs.filter(vlan=vlan)
        arp_type = self.request.query_params.get("arp_type")
        if arp_type:
            qs = qs.filter(arp_type=arp_type)
        return qs


# 云平台 SLB 配置行（只读）：写入只由 ingest 的 sync_aliyun_slb 负责
class AliyunLoadBalancerViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AliyunLoadBalancer.objects.all()
    serializer_class = AliyunLoadBalancerSerializer
    search_fields = ("load_balancer_id", "load_balancer_name", "address", "vpc_id")
    ordering_fields = ("load_balancer_id", "load_balancer_name", "created_at")


class AliyunLbListenerViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AliyunLbListener.objects.select_related("load_balancer").all()
    serializer_class = AliyunLbListenerSerializer
    search_fields = ("port", "protocol", "load_balancer__load_balancer_id", "load_balancer__load_balancer_name", "load_balancer__address")
    ordering_fields = ("port", "protocol", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        load_balancer_id = self.request.query_params.get("load_balancer")
        if load_balancer_id:
            qs = qs.filter(load_balancer__load_balancer_id=load_balancer_id)
        return qs


class AliyunLbServerGroupViewSet(viewsets.ReadOnlyModelViewSet):
    # backends 预取后 backends.count() 走缓存，不逐行查库
    queryset = AliyunLbServerGroup.objects.select_related("load_balancer").prefetch_related("backends")
    serializer_class = AliyunLbServerGroupSerializer
    search_fields = ("server_group_id", "name", "load_balancer__load_balancer_id")
    ordering_fields = ("name", "group_type", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        load_balancer_id = self.request.query_params.get("load_balancer")
        if load_balancer_id:
            qs = qs.filter(load_balancer__load_balancer_id=load_balancer_id)
        group_type = self.request.query_params.get("group_type")
        if group_type:
            qs = qs.filter(group_type=group_type)
        return qs


class AliyunLbBackendServerViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AliyunLbBackendServer.objects.select_related("server_group").all()
    serializer_class = AliyunLbBackendServerSerializer
    search_fields = ("server_id", "address", "server_group__name", "server_group__server_group_id")
    ordering_fields = ("address", "weight", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        server_group_id = self.request.query_params.get("server_group")
        if server_group_id:
            qs = qs.filter(server_group__server_group_id=server_group_id)
        return qs


class AliyunLbRuleViewSet(viewsets.ReadOnlyModelViewSet):
    """转发规则：按实例或目标服务器组过滤，域名 / 路径在 search_fields 里可直接搜。"""

    queryset = AliyunLbRule.objects.select_related("load_balancer").all()
    serializer_class = AliyunLbRuleSerializer
    search_fields = ("rule_id", "rule_name", "domain", "url", "server_group_id")
    ordering_fields = ("listener_port", "domain", "url", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        if params.get("load_balancer"):
            qs = qs.filter(load_balancer__load_balancer_id=params["load_balancer"])
        if params.get("server_group"):
            qs = qs.filter(server_group_id=params["server_group"])
        return qs


class AliyunLbDefaultBackendViewSet(viewsets.ReadOnlyModelViewSet):
    # 实例默认后端服务器组（没挂组的监听直接打这组成员）
    queryset = AliyunLbDefaultBackend.objects.select_related("load_balancer").all()
    serializer_class = AliyunLbDefaultBackendSerializer
    search_fields = ("server_id", "address", "load_balancer__load_balancer_id")
    ordering_fields = ("address", "weight", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("load_balancer"):
            qs = qs.filter(load_balancer__load_balancer_id=self.request.query_params["load_balancer"])
        return qs


class AliyunProtocolViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AliyunProtocol.objects.select_related("listener__load_balancer").all()
    serializer_class = AliyunProtocolSerializer
    search_fields = ("port", "protocol", "scheduler", "tls_cipher_policy_id", "certificate_id", "acl_id")
    ordering_fields = ("port", "protocol", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        if params.get("load_balancer"):
            qs = qs.filter(listener__load_balancer__load_balancer_id=params["load_balancer"])
        if params.get("tls_cipher_policy"):
            qs = qs.filter(tls_cipher_policy_id=params["tls_cipher_policy"])
        return qs


class AliyunProfileViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AliyunProfile.objects.all()
    serializer_class = AliyunProfileSerializer
    search_fields = ("profile_id", "name", "account")
    ordering_fields = ("name", "profile_type", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        if params.get("profile_type"):
            qs = qs.filter(profile_type=params["profile_type"])
        if params.get("account"):
            qs = qs.filter(account=params["account"])
        return qs


# 软资产证据链（T4 详情展开）：按归一键反查配置行全参数，配置行只读、接口只读


@api_view(["GET"])
def domain_asset_evidence(request, pk: int):
    """域名资产的 GTM 证据链: GET /api/configs/domain-assets/<pk>/evidence/

    按资产维度（fqdn + 记录类型 + 内外网）反查对应设备上的 WideIP → 池 → 成员
    → GTM 虚拟服务器 / GTM 服务器全部参数，前端资产页展开时懒加载。
    """
    asset = DomainAsset.objects.filter(pk=pk).first()
    if asset is None:
        return Response({"error": "域名资产不存在"}, status=http_status.HTTP_404_NOT_FOUND)
    return Response(domain_evidence(asset.fqdn, asset.rtype, asset.scope))


@api_view(["GET"])
def load_balancer_service_evidence(request, pk: int):
    """负载均衡服务资产的 LTM 证据链: GET /api/configs/load-balancer-services/<pk>/evidence/

    按归一键（``VIP#port``）反查所有设备上的虚拟服务器 → 池 → 成员全部参数，
    云 SLB 资产附监听段（实例 / 监听 / 服务器组 / 后端）。
    """
    asset = LoadBalancerService.objects.filter(pk=pk).first()
    if asset is None:
        return Response({"error": "负载均衡服务资产不存在"}, status=http_status.HTTP_404_NOT_FOUND)
    return Response(lb_service_evidence(asset.vip, asset.port))
