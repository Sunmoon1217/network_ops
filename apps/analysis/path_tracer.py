"""路径追踪：模拟报文从源到目的逐跳转发（LB 匹配 → 策略 → NAT → 路由 → 下一跳）。

VRF 判定优先级、路由链终点判定与几个会导致接口 500 的坑，见 handbook/analysis.md
"""

import ipaddress
from dataclasses import dataclass, field

from assets.models import Device, Subnet
from configs.models import AddressBook, Interface, LtmPoolMember, LtmVirtualServer, NatRule, Policy, Route, Service, Vrf

MAX_HOPS = 50
MAX_ADDRESSBOOK_RECURSION = 10


@dataclass
class HopResult:
    device_name: str
    device_id: int
    device_type: str
    zone: str
    vrf: str = "default"
    matched_policy: dict | None = None
    matched_nat: dict | None = None
    matched_route: dict | None = None
    matched_vs: dict | None = None
    action: str = "allow"
    src_before: str = ""
    src_after: str = ""
    dst_before: str = ""
    dst_after: str = ""
    port_before: str = ""
    port_after: str = ""


@dataclass
class TraceResult:
    hops: list[HopResult] = field(default_factory=list)
    final_src: str = ""
    final_dst: str = ""
    final_port: str = ""
    blocked: bool = False
    blocked_by: str = ""
    lb_backend: list[dict] = field(default_factory=list)
    error: str = ""


@dataclass
class _AbMatcher:
    """地址簿预解析后的匹配结构（ipaddress 对象只建一次，整条追踪复用）"""

    kind: str  # host / subnet / range / group
    address: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    network: ipaddress.IPv4Network | ipaddress.IPv6Network | None = None
    start: int = 0
    end: int = 0


def _preparse_addressbook(ab: AddressBook) -> _AbMatcher | None:
    """把一条地址簿解析成匹配结构；字段缺失或格式非法时返回 None。

    ``host`` 类型是域名，不参与基于 IP 的路径匹配（返回 None）；单 IP 已归到
    ``subnet``（前缀 32/128），按网段或单地址处理。
    """
    if ab.address_type == "subnet" and ab.ip_start:
        try:
            if ab.ip_netmask:
                network = ipaddress.ip_network(f"{ab.ip_start}/{ab.ip_netmask}", strict=False)
                return _AbMatcher("subnet", network=network)
            start = ipaddress.ip_address(ab.ip_start)
            end = ipaddress.ip_address(ab.ip_end or ab.ip_start)
            if start == end:
                return _AbMatcher("host", address=start)
            return _AbMatcher("range", start=int(start), end=int(end))
        except ValueError:
            return None
    if ab.address_type == "range" and ab.ip_start and ab.ip_end:
        try:
            return _AbMatcher("range", start=int(ipaddress.ip_address(ab.ip_start)), end=int(ipaddress.ip_address(ab.ip_end)))
        except ValueError:
            return None
    if ab.address_type == "addressbook":
        return _AbMatcher("group")
    return None


class TraceIndex:
    """一次 ``trace_path`` 内复用的只读索引（请求级生命周期，用完即弃）。

    子网 / 地址簿 / 追踪路由在入口预载一次并把网段字符串预解析成 ``ipaddress``
    对象；策略 / NAT / VRF 路由表按设备 / VRF 懒加载。同一次追踪内不再逐跳
    重复查库与重复解析。取代旧的模块级 ``_subnet_cache`` / ``_route_cache``：
    worker 长驻进程下模块级缓存永不失效，配置更新后会读到陈旧数据。
    """

    def __init__(self) -> None:
        self._subnets: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, Subnet]] = []
        for subnet in Subnet.objects.all():
            try:
                network = ipaddress.ip_network(subnet.network, strict=False)
            except ValueError:
                continue
            self._subnets.append((network, subnet))
        # 前缀长的排前面：首个命中即最长前缀（稳定排序保留库内同前缀的先后序）
        self._subnets.sort(key=lambda pair: pair[0].prefixlen, reverse=True)

        # 地址簿全量 + children 预取（两条查询）；children 序与 ab.children.all() 一致
        self._addressbooks: list[AddressBook] = []
        self._ab_children: dict[int, list[AddressBook]] = {}
        self._ab_matchers: dict[int, _AbMatcher | None] = {}
        for ab in AddressBook.objects.prefetch_related("children"):
            self._addressbooks.append(ab)
            self._ab_children[ab.pk] = list(ab.children.all())
            self._ab_matchers[ab.pk] = _preparse_addressbook(ab)

        # 按设备 / VRF / 名称懒加载的缓存
        self._policies: dict[int, list[Policy]] = {}
        self._nats: dict[int, list[NatRule]] = {}
        self._routes_by_vrf: dict[int, list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, Route]]] = {}
        self._vrfs: dict[tuple[int, str], Vrf | None] = {}
        self._tracking_routes: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, Route]] | None = None
        self._device_by_ip: dict[str, Device | None] = {}
        self._device_by_interface: dict[tuple[int, str], Device | None] = {}
        self._translated_ip: dict[str, str | None] = {}
        self._translated_port: dict[str, str | None] = {}

    def find_subnet(self, ip_str: str) -> Subnet | None:
        """IP 所属子网（最长前缀优先；IP 非法返回 None）"""
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return None
        for network, subnet in self._subnets:
            if ip in network:
                return subnet
        return None

    def match_address_list(self, ip_str: str, address_books) -> bool:
        """IP 是否命中任一地址簿（递归展开地址簿组）"""
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return False
        return any(self._ip_in_addressbook(ip, ab.pk, set(), 0) for ab in address_books)

    def _ip_in_addressbook(self, ip: ipaddress.IPv4Address | ipaddress.IPv6Address, ab_pk: int, visited: set[int], depth: int) -> bool:
        """按 pk 走内存里的地址簿树（children 已预取，不再逐层查库）"""
        if depth > MAX_ADDRESSBOOK_RECURSION or ab_pk in visited:
            return False
        matcher = self._ab_matchers.get(ab_pk)
        if matcher is None:
            return False
        visited.add(ab_pk)
        if matcher.kind == "host":
            return ip == matcher.address
        if matcher.kind == "subnet" and matcher.network is not None:
            return ip in matcher.network
        if matcher.kind == "range":
            return matcher.start <= int(ip) <= matcher.end
        # group：任一子地址簿命中即命中
        return any(self._ip_in_addressbook(ip, child.pk, visited, depth + 1) for child in self._ab_children.get(ab_pk, []))

    def policies_for(self, device_id: int) -> list[Policy]:
        """设备的启用策略（M2M 已预取；同一次追踪内复用）"""
        if device_id not in self._policies:
            self._policies[device_id] = list(
                Policy.objects.filter(device_id=device_id, enabled=True).order_by("order").prefetch_related("source_addresses", "destination_addresses", "services")
            )
        return self._policies[device_id]

    def nats_for(self, device_id: int) -> list[NatRule]:
        """设备的启用 NAT 规则（FK select_related + M2M prefetch；同一次追踪内复用）"""
        if device_id not in self._nats:
            self._nats[device_id] = list(
                NatRule.objects.filter(device_id=device_id, enabled=True)
                .order_by("order")
                .select_related("translated_source", "translated_destination", "translated_service")
                .prefetch_related("source_addresses", "destination_addresses", "services")
            )
        return self._nats[device_id]

    def match_policy(self, src_ip: str, dst_ip: str, port: str, device: Device) -> dict | None:
        """匹配访问策略"""
        for policy in self.policies_for(device.pk):
            src_books = list(policy.source_addresses.all())
            dst_books = list(policy.destination_addresses.all())
            services = list(policy.services.all())
            src_ok = not src_books or self.match_address_list(src_ip, src_books)
            dst_ok = not dst_books or self.match_address_list(dst_ip, dst_books)
            port_ok = not services or _match_service(port, services)
            if src_ok and dst_ok and port_ok:
                return {
                    "id": policy.pk,
                    "policy_id": policy.policy_id,
                    "name": policy.name,
                    "action": policy.action,
                }
        return None

    def match_nat(self, src: str, dst: str, port: str, device: Device) -> dict | None:
        """匹配 NAT 规则"""
        for rule in self.nats_for(device.pk):
            src_books = list(rule.source_addresses.all())
            dst_books = list(rule.destination_addresses.all())
            services = list(rule.services.all())
            src_ok = not src_books or self.match_address_list(src, src_books)
            dst_ok = not dst_books or self.match_address_list(dst, dst_books)
            port_ok = not services or _match_service(port, services)
            if src_ok and dst_ok and port_ok:
                result = {"id": rule.pk, "name": rule.name, "nat_type": rule.nat_type}
                if rule.translated_source:
                    result["translated_source"] = rule.translated_source.name or ""
                if rule.translated_destination:
                    result["translated_destination"] = rule.translated_destination.name or ""
                if rule.translated_service:
                    result["translated_service"] = rule.translated_service.name
                return result
        return None

    def vrf_for(self, device_id: int, name: str) -> Vrf | None:
        """设备 + 名称查 VRF（同一次追踪内复用）"""
        key = (device_id, name)
        if key not in self._vrfs:
            self._vrfs[key] = Vrf.objects.filter(device_id=device_id, name=name).first()
        return self._vrfs[key]

    def routes_for_vrf(self, vrf_id: int) -> list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, Route]]:
        """VRF 路由表，destination 预解析并按前缀长度降序（首个命中即最长前缀）"""
        if vrf_id not in self._routes_by_vrf:
            entries: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, Route]] = []
            for route in Route.objects.filter(vrf_id=vrf_id, enabled=True):
                try:
                    entries.append((ipaddress.ip_network(route.destination, strict=False), route))
                except ValueError:
                    continue
            entries.sort(key=lambda pair: pair[0].prefixlen, reverse=True)
            self._routes_by_vrf[vrf_id] = entries
        return self._routes_by_vrf[vrf_id]

    def tracking_routes(self) -> list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, Route]]:
        """全部启用且带目的网段的路由（VRF 路由链跟踪用；destination 预解析）"""
        if self._tracking_routes is None:
            entries: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, Route]] = []
            for route in Route.objects.filter(enabled=True, destination__isnull=False).select_related("vrf__device"):
                try:
                    entries.append((ipaddress.ip_network(route.destination, strict=False), route))
                except ValueError:
                    continue
            self._tracking_routes = entries
        return self._tracking_routes

    def device_for_ip(self, ip_str: str) -> Device | None:
        """接口 IP → 设备（同一次追踪内复用）"""
        if ip_str not in self._device_by_ip:
            self._device_by_ip[ip_str] = _load_device_for_ip(ip_str)
        return self._device_by_ip[ip_str]

    def device_by_interface(self, device: Device, interface_name: str) -> Device | None:
        """本设备出接口的对端设备（同一次追踪内复用）"""
        key = (device.pk, interface_name)
        if key not in self._device_by_interface:
            interface = Interface.objects.filter(device=device, interface=interface_name).first()
            found = None
            if interface and interface.ip_address:
                found = self.device_for_ip(interface.ip_address)
            self._device_by_interface[key] = found
        return self._device_by_interface[key]

    def resolve_translated_ip(self, name: str) -> str | None:
        """NAT 转换后的地址簿名 → 首个可用地址（同一次追踪内复用）"""
        if name in self._translated_ip:
            return self._translated_ip[name]
        # 同名按 pk 序取首条，与 AddressBook.objects.filter(name=name).order_by("pk").first() 一致
        ab = min((item for item in self._addressbooks if item.name == name), key=lambda item: item.pk, default=None)
        value: str | None = None
        if ab:
            if ab.ip_start:
                value = str(ab.ip_start)
            else:
                # children 已预取；这里显式按 pk 取首个，不依赖 children 的默认排序
                children = self._ab_children.get(ab.pk) or []
                child = min(children, key=lambda item: item.pk, default=None) if children else None
                if child and child.ip_start:
                    value = str(child.ip_start)
        self._translated_ip[name] = value
        return value

    def resolve_translated_port(self, name: str) -> str | None:
        """NAT 转换后的服务名 → 端口（跳过空 port 的 any 占位行；同一次追踪内复用）"""
        if name in self._translated_port:
            return self._translated_port[name]
        svc = Service.objects.filter(name=name).exclude(port="").order_by("pk").first()
        self._translated_port[name] = svc.port if svc else None
        return self._translated_port[name]


def _load_device_for_ip(ip_str: str) -> Device | None:
    """接口 IP → 设备（无缓存版，缓存由 ``TraceIndex.device_for_ip`` 负责）"""
    try:
        ipaddress.ip_address(ip_str)
    except ValueError:
        return None
    # 显式 pk 序：不依赖模型默认排序，保持「取最早创建记录」的原有语义
    interface = Interface.objects.select_related("device").filter(ip_address=ip_str).order_by("pk").first()
    return interface.device if interface else None


def _match_service(port_str: str, services) -> bool:
    """匹配服务端口"""
    if not port_str:
        return False
    for svc in services:
        port_range = svc.port or svc.port2
        if svc.port and svc.port2:
            port_range = f"{svc.port}-{svc.port2}"
        if not port_range:
            continue
        for part in port_range.split(","):
            part = part.strip()
            if "-" in part:
                start, end = part.split("-", 1)
                if int(start) <= int(port_str) <= int(end):
                    return True
            elif int(port_str) == int(part):
                return True
    return False


def _find_gateway_device_for_ip(index: TraceIndex, ip_str: str) -> Device | None:
    """通过 IP 查找网关设备：IP 所在子网的 gateway 再反查设备"""
    try:
        ipaddress.ip_address(ip_str)
    except ValueError:
        return None

    subnet = index.find_subnet(ip_str)
    if not subnet or not subnet.gateway:
        return None

    return index.device_for_ip(subnet.gateway)


def _find_device_by_interface(index: TraceIndex, device: Device, interface_name: str) -> Device | None:
    """通过接口名查找连接的设备（带同次追踪缓存）"""
    return index.device_by_interface(device, interface_name)


def _find_vrf_for_ip(index: TraceIndex, ip_str: str) -> str:
    """通过IP查找所属VRF（从 Subnet 表查；表里有 0.0.0.0/0 兜底，无需 Interface 回退）。

    优先级：device → 专线 tag → 0.0.0.0/0（internet）→ datacenter+securityzone
    （路由链跟踪）→ gateway → default。详见 handbook/analysis.md
    """
    subnet = index.find_subnet(ip_str)
    if not subnet:
        return "default"

    # 1. Subnet指定了VRF → 直接返回
    if subnet.vrf:
        return subnet.vrf

    # 2. 专线 → 合作方名称作为VRF
    tag_names = list(subnet.tags.values_list("name", flat=True))
    if "专线" in tag_names:
        return _find_vrf_from_dedicated_line(subnet)

    # 3. 0.0.0.0/0 或 ::/0 → 互联网
    try:
        network = ipaddress.ip_network(subnet.network, strict=False)
        if network.prefixlen == 0:
            return "internet"
    except ValueError:
        pass

    # 4. datacenter + securityzone → 查路由表跟踪
    if subnet.datacenter and subnet.security_zone:
        return _find_vrf_from_routing_table(index, ip_str, subnet)

    # 5. 有gateway → 网关设备VRF
    if subnet.gateway:
        gw_device = index.device_for_ip(subnet.gateway)
        if gw_device:
            vrf = index.vrf_for(gw_device.pk, "default")
            if vrf:
                return "default"
            vrf = Vrf.objects.filter(device=gw_device).order_by("pk").first()
            return vrf.name if vrf else "default"

    return "default"


def _find_vrf_from_routing_table(index: TraceIndex, ip_str: str, subnet) -> str:
    """通过设备路由表查找VRF（datacenter + securityzone 场景）。

    沿「包含该网段且前缀相同」的路由逐跳跟踪，**终点 = 没有该网段特定路由的设备**。
    追踪例与判据见 handbook/analysis.md
    """
    visited: set[int] = set()  # 设备ID环路检测

    # 匹配「包含该网段且前缀相同」的路由；路由已预解析，这里只做内存比对
    # （版本已显式比对，包含关系用区间比较表达，等价于 subnet_of 且免去 IPv4/IPv6 联合类型的类型告警）
    matching_routes = []
    subnet_network = ipaddress.ip_network(subnet.network, strict=False)
    subnet_start, subnet_end = int(subnet_network.network_address), int(subnet_network.broadcast_address)
    for route_network, route in index.tracking_routes():
        if route_network.version != subnet_network.version:
            continue
        if int(route_network.network_address) >= subnet_start and int(route_network.broadcast_address) <= subnet_end and subnet_network.prefixlen == route_network.prefixlen:
            device_id = route.vrf.device.pk if route.vrf and route.vrf.device else None
            if device_id:
                matching_routes.append((route, device_id, route_network.prefixlen))

    if not matching_routes:
        return ""

    # 按设备分组，每台设备取最长前缀
    device_routes: dict[int, tuple] = {}
    for route, device_id, prefixlen in matching_routes:
        if device_id not in device_routes or prefixlen > device_routes[device_id][1]:
            device_routes[device_id] = (route, prefixlen)

    # 从任意设备开始跟踪路由链
    current_device_id = next(iter(device_routes))

    for _ in range(20):  # 最多跟踪20跳
        if current_device_id in visited:
            break
        visited.add(current_device_id)

        if current_device_id not in device_routes:
            break

        route, _ = device_routes[current_device_id]

        # 下一跳是IP地址
        if route.nexthop and _is_ip_address(route.nexthop):
            next_device = index.device_for_ip(route.nexthop)
            if not next_device:
                break
            next_device_id = next_device.pk
        # 下一跳是接口
        elif route.interface:
            device = route.vrf.device if route.vrf else None
            if not device:
                break
            next_device = _find_device_by_interface(index, device, route.interface)
            if not next_device:
                break
            next_device_id = next_device.pk
        else:
            break

        # 下一台设备没有该网段的特定路由 → 当前设备是终点
        if next_device_id not in device_routes:
            vrf = route.vrf
            return vrf.name if vrf else "default"

        current_device_id = next_device_id

    # 找不到终点，返回最后一个设备的VRF
    if current_device_id in device_routes:
        route, _ = device_routes[current_device_id]
        return route.vrf.name if route.vrf else "default"

    return ""


def _find_vrf_from_dedicated_line(subnet) -> str:
    """专线合作方VRF查找。

    通过专线子网的tag确定合作方名称，作为独立VRF。
    tag中应包含合作方名称，如果没有，显示未知合作方。
    """
    tag_names = list(subnet.tags.values_list("name", flat=True))
    partner_tags = [t for t in tag_names if t != "专线"]
    if partner_tags:
        return partner_tags[0]
    return "未知合作方"


def _find_best_route(index: TraceIndex, device: Device, dst_ip: str, vrf_name: str = "default") -> tuple[Route | None, str]:
    """在 VRF 中查找最精确路由（路由表与 VRF 查询都走同次追踪缓存）"""
    try:
        dst = ipaddress.ip_address(dst_ip)
    except ValueError:
        return None, vrf_name

    vrf = index.vrf_for(device.pk, vrf_name)
    if not vrf:
        return None, vrf_name

    # 路由已按前缀长度降序，首个包含目的地址的即最长前缀
    for network, route in index.routes_for_vrf(vrf.pk):
        if dst in network:
            return route, vrf_name
    return None, vrf_name


def _find_lb_backend(dst_ip: str, dst_port: str) -> list[dict]:
    """查找负载均衡后端"""
    # queryset 与最终拿到的实例分开命名：复用 vs 会让类型检查器把后面那个
    # Optional 实例当成 QuerySet，vs.device_id / vs.pool 就全成了属性错误
    queryset = LtmVirtualServer.objects.filter(vs_address=dst_ip)
    if dst_port:
        queryset = queryset.filter(vs_port=dst_port)
    vs = queryset.order_by("pk").first()
    if not vs:
        return []
    return [{"name": m.name, "address": m.address} for m in LtmPoolMember.objects.filter(device_id=vs.device_id, pool_name=vs.pool) if vs.pool if m.address]


def _is_ip_address(s: str) -> bool:
    """判断是否为IP地址。委托给 ``netops.utils.ip.is_valid_ip``。"""
    from netops.utils.ip import is_valid_ip

    return is_valid_ip(s)


def trace_path(src_ip: str, dst_ip: str, dst_port: str, max_hops: int = MAX_HOPS) -> TraceResult:
    """路径追踪主函数：查源目设备与 VRF → 逐跳 LB / 策略 / NAT / 路由 → 返回 HopResult 列表。"""
    result = TraceResult(final_src=src_ip, final_dst=dst_ip, final_port=dst_port)
    max_hops = min(max_hops, MAX_HOPS)
    index = TraceIndex()
    has_port = bool(dst_port)

    current_src, current_dst, current_port = src_ip, dst_ip, dst_port
    original_src = src_ip  # 原始源IP用于策略匹配
    visited_vrfs: set[str] = set()

    # 查找源目设备
    src_device = _find_gateway_device_for_ip(index, src_ip) or index.device_for_ip(src_ip)
    dst_device = _find_gateway_device_for_ip(index, dst_ip) or index.device_for_ip(dst_ip)

    if not src_device or not dst_device:
        result.error = "无法找到源或目的设备"
        return result

    # 同一设备直接返回
    if src_device == dst_device:
        result.hops.append(
            HopResult(
                device_name=src_device.hostname,
                device_id=src_device.pk,
                device_type=src_device.device_type,
                zone=src_device.security_zone.name if src_device.security_zone else "",
                src_before=src_ip,
                dst_before=dst_ip,
                src_after=src_ip,
                dst_after=dst_ip,
                port_before=dst_port,
                port_after=dst_port,
            )
        )
        return result

    # 查找源目VRF
    src_vrf = _find_vrf_for_ip(index, src_ip)
    dst_vrf = _find_vrf_for_ip(index, dst_ip)

    # 如果源目VRF相同，直接返回
    if src_vrf == dst_vrf:
        result.hops.append(
            HopResult(
                device_name=src_device.hostname,
                device_id=src_device.pk,
                device_type=src_device.device_type,
                zone=src_device.security_zone.name if src_device.security_zone else "",
                vrf=src_vrf,
                src_before=src_ip,
                dst_before=dst_ip,
                src_after=src_ip,
                dst_after=dst_ip,
                port_before=dst_port,
                port_after=dst_port,
            )
        )
        return result

    # 无端口时，外网源地址必须指定目的端口
    if not has_port and src_vrf == "internet":
        result.error = "请输入目的端口"
        return result

    # 使用源VRF开始追踪
    vrf_name = src_vrf

    # 主循环
    for hop_count in range(max_hops):
        # VRF环路检测
        if vrf_name in visited_vrfs:
            result.error = f"VRF环路: {vrf_name}"
            break
        visited_vrfs.add(vrf_name)

        # 1. 获取设备信息
        device_addr = ""
        if hop_count > 0:
            conn_intf = Interface.objects.filter(device=src_device, ip_address__isnull=False).order_by("pk").first()
            # ip_address 可空，直接赋值会把 None 混进 str
            device_addr = (conn_intf.ip_address or "") if conn_intf else ""

        subnet = index.find_subnet(current_src if hop_count == 0 else device_addr)
        zone = (subnet.security_zone.name if subnet and subnet.security_zone else "") or (src_device.security_zone.name if src_device.security_zone else "")

        hop = HopResult(
            device_name=src_device.hostname,
            device_id=src_device.pk,
            device_type=src_device.device_type,
            zone=zone,
            vrf=vrf_name,
            src_before=current_src,
            dst_before=current_dst,
            port_before=current_port,
        )

        # 2. LB设备检查（无端口时跳过后端查询）
        if has_port and src_device.device_type == "slb":
            lb_backends = _find_lb_backend(current_dst, current_port)
            if lb_backends:
                hop.matched_vs = {
                    "vs_address": current_dst,
                    "vs_port": current_port,
                    "backends": lb_backends,
                }
                result.hops.append(hop)
                result.final_src, result.final_dst, result.final_port = (
                    current_src,
                    current_dst,
                    current_port,
                )
                result.lb_backend = lb_backends
                return result

        # 3. 防火墙策略匹配（无端口时跳过）
        if has_port and src_device.device_type == "firewall":
            policy = index.match_policy(original_src, current_dst, current_port, src_device)
            if policy:
                hop.matched_policy = policy
                hop.action = policy["action"]
                if policy["action"] == "deny":
                    result.blocked = True
                    result.blocked_by = f"{src_device.hostname} - {policy['name']}"
                    result.hops.append(hop)
                    result.final_src, result.final_dst, result.final_port = (
                        current_src,
                        current_dst,
                        current_port,
                    )
                    return result

        # 4. NAT匹配（无端口时跳过）
        nat = index.match_nat(current_src, current_dst, current_port, src_device) if has_port else None
        if nat:
            hop.matched_nat = nat
            if nat["nat_type"] == "snat" and "translated_source" in nat:
                new_src = index.resolve_translated_ip(nat["translated_source"])
                if new_src:
                    hop.src_after = new_src
                    current_src = new_src
            elif nat["nat_type"] == "dnat":
                if "translated_destination" in nat:
                    new_dst = index.resolve_translated_ip(nat["translated_destination"])
                    if new_dst:
                        hop.dst_after = new_dst
                        current_dst = new_dst
                if "translated_service" in nat:
                    new_port = index.resolve_translated_port(nat["translated_service"])
                    if new_port:
                        hop.port_after = new_port
                        current_port = new_port

        # 5. 查找路由
        route, current_vrf = _find_best_route(index, src_device, current_dst, vrf_name)
        if not route:
            result.hops.append(hop)
            result.final_src, result.final_dst, result.final_port = (
                current_src,
                current_dst,
                current_port,
            )
            break

        hop.matched_route = {
            "id": route.pk,
            "destination": route.destination,
            "nexthop": route.nexthop or "",
            "interface": route.interface or "",
            "protocol": route.protocol,
        }

        # 6. 直连路由 → 尝试通过出接口查找下一跳设备
        next_device = None
        if route.nexthop and _is_ip_address(route.nexthop):
            next_device = index.device_for_ip(route.nexthop)
            current_src = route.nexthop
        elif route.interface:
            next_device = _find_device_by_interface(index, src_device, route.interface)
            if next_device:
                conn_intf = Interface.objects.filter(device=src_device, interface=route.interface).first()
                if conn_intf and conn_intf.ip_address:
                    current_src = conn_intf.ip_address

        if not next_device:
            result.hops.append(hop)
            result.final_src, result.final_dst, result.final_port = (
                current_src,
                current_dst,
                current_port,
            )
            break

        # 7. 更新VRF（使用接收接口VRF，避免被覆盖）
        recv_intf = Interface.objects.select_related("vrf").filter(device=next_device, ip_address=route.nexthop).first()
        if recv_intf and recv_intf.vrf:
            # 要的是 VRF 名字不是 Vrf 对象：vrf_name 后面用于 filter(name=...)、
            # 放 visited_vrfs 做环路判断、塞进 HopResult.vrf 返回，赋对象三者全坏。
            vrf_name = recv_intf.vrf.name
        elif current_vrf != "default":
            vrf_name = current_vrf

        result.hops.append(hop)
        src_device = next_device

    result.final_src = current_src
    result.final_dst = current_dst
    result.final_port = current_port
    return result
