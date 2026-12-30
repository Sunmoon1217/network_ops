from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, cast

from ttp import ttp

_TMPLS_DIR = Path(__file__).resolve().parent / "tmpls"


def _get_template_path(template_name: str) -> str:
    """在 tmpls/configs 和 tmpls/running 中查找模板"""
    for subdir in ("configs", "running"):
        path = _TMPLS_DIR / subdir / template_name
        if path.exists():
            return path.as_posix()
    raise FileNotFoundError(f"模板文件不存在: {template_name}")


class BaseParser(ABC):
    """解析器基类，纯函数，无 Django 依赖"""

    template_name: str = ""
    # 模板产出的顶层数据键（对应 TTP 模板的顶层 group 名）。
    # 契约测试会校验它与模板是否一致；映射清单接口用它判断"产出但无人消费"。
    provides_keys: list[str] = []

    @abstractmethod
    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析原始配置文本，返回结构化数据"""

    def _run_ttp(self, raw_text: str) -> Any:

        template_path = _get_template_path(self.template_name)
        parser = ttp(data=raw_text, template=template_path)
        parser.parse()
        return parser.result(format="raw")


class ParserFactory:
    """解析器工厂 - 根据厂商和设备类型分发到对应解析器"""

    _registry: dict[tuple[str, str], type[BaseParser]] = {}

    _vendor_aliases: dict[str, str] = {
        "H3C": "H3C",
        "华三": "H3C",
        "新华三": "H3C",
        "h3c": "H3C",
        "华为": "Huawei",
        "Huawei": "Huawei",
        "huawei": "Huawei",
        "迈普": "Maipu",
        "Maipu": "Maipu",
        "锐捷": "Ruijie",
        "Ruijie": "Ruijie",
        "思科": "Cisco",
        "Cisco": "Cisco",
        "山石": "Hillstone",
        "Hillstone": "Hillstone",
        "A10": "A10",
        "a10": "A10",
        "F5": "F5",
        "f5": "F5",
        "天融信": "TopSec",
        "topsec": "TopSec",
        "TopSec": "TopSec",
        "TS": "TopSec",
    }

    @classmethod
    def register(cls, vendor: str, device_type: str):
        def decorator(parser_cls: type[BaseParser]) -> type[BaseParser]:
            cls._registry[(vendor, device_type)] = parser_cls
            return parser_cls

        return decorator

    @classmethod
    def _normalize_vendor(cls, vendor_name: str) -> str:
        if not vendor_name:
            return ""
        if vendor_name in cls._vendor_aliases:
            return cls._vendor_aliases[vendor_name]
        lower = vendor_name.lower()
        for alias, canonical in cls._vendor_aliases.items():
            if alias.lower() == lower:
                return canonical
        return vendor_name

    @classmethod
    def get_parser(cls, device) -> BaseParser:
        # 先查型号：没有型号就拿不到厂商。不拦住的话会抛 AttributeError，
        # 而调用方是按 ValueError 处理"无匹配解析器"的，两条路径的诊断信息完全不同。
        if not device.device_model_id:
            raise ValueError(f"设备 {device.hostname} 未设置型号，无法确定厂商")
        vendor = device.device_model.vendor.name
        device_type = device.device_type
        normalized = cls._normalize_vendor(vendor)
        parser_cls = cls._registry.get((normalized, device_type))
        if not parser_cls:
            raise ValueError(f"未注册的解析器: vendor={vendor!r}, type={device_type!r}")
        return parser_cls()

    @classmethod
    def get_parser_by_keys(cls, vendor: str, device_type: str) -> BaseParser:
        normalized = cls._normalize_vendor(vendor)
        parser_cls = cls._registry.get((normalized, device_type))
        if not parser_cls:
            raise ValueError(f"未注册的解析器: vendor={vendor!r}, type={device_type!r}")
        return parser_cls()

    @classmethod
    def available_parsers(cls) -> list[tuple[str, str]]:
        return list(cls._registry.keys())


def _extract_ttp_result(result: list) -> dict[str, Any]:
    """从 TTP 原始结果中提取第一个匹配组的字典。"""
    if isinstance(result, list) and result:
        first_group = result[0]
        if isinstance(first_group, list) and first_group:
            return cast(dict[str, Any], first_group[0])
    return {}


@ParserFactory.register("A10", "slb")
class A10SLBParser(BaseParser):
    """A10 负载均衡配置解析器。"""

    template_name = "a10_slb.ttp"
    provides_keys = ["servers", "service_groups", "virtual_server", "account"]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析 A10 SLB 配置文本。

        Returns:
            包含 servers, service_groups, virtual_server 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("Cisco", "firewall")
class CiscoFWParser(BaseParser):
    """思科 ASA 防火墙配置解析器。"""

    template_name = "cisco_fw.ttp"
    provides_keys = ["hostname", "version", "interfaces", "static_routes", "acl", "nat", "object_groups", "usernames"]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析思科 ASA 防火墙配置文本。

        Returns:
            包含 interfaces, static_routes, acl, nat 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("F5", "gslb")
class F5GTMParser(BaseParser):
    """F5 GTM (DNS) 负载均衡配置解析器。"""

    template_name = "f5_gtm.ttp"
    provides_keys = ["datacenters", "regions", "servers", "topologies", "monitors", "pools", "wideips"]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析 F5 GTM 配置文本。

        Returns:
            包含 datacenters, servers, pools, wideips 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("F5", "slb")
class F5LTMParser(BaseParser):
    """F5 LTM (Local Traffic Manager) 负载均衡配置解析器。"""

    template_name = "f5_ltm.ttp"
    provides_keys = ["nodes", "pools", "virtuals", "tmc"]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析 F5 LTM 配置文本。

        Returns:
            包含 nodes, pools, virtuals 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("H3C", "switch")
class H3CSwitchParser(BaseParser):
    """H3C Comware 交换机配置解析器。"""

    template_name = "h3c_switch.ttp"
    provides_keys = [
        "hostname",
        "version",
        "vpn_instances",
        "irf",
        "dhcp",
        "lldp",
        "vlans",
        "stp",
        "dhcp_pools",
        "interfaces",
        "static_routes",
        "snmp",
        "ssh",
        "radius",
        "domains",
        "domain_default",
        "roles",
        "local_users",
    ]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析 H3C 交换机配置文本。

        Returns:
            包含 interfaces, vlans, vpn_instances 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("H3C", "router")
class H3CRouterParser(BaseParser):
    """H3C Comware 路由器配置解析器。"""

    template_name = "h3c_router.ttp"
    provides_keys = [
        "hostname",
        "version",
        "vpn_instances",
        "interfaces",
        "static_routes",
        "ospf",
        "bgp",
        "snmp",
        "ssh",
    ]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析 H3C 路由器配置文本。

        Returns:
            包含 interfaces, vpn_instances, static_routes 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("H3C", "wirelessac")
class H3CWireLessACParser(BaseParser):
    """H3C Comware 无线AC控制器配置解析器。"""

    template_name = "h3c_wirelessac.ttp"
    # 与模板顶层键逐一对齐（契约测试要求完全一致）：无线 AC 同为 Comware，模板复用交换机语法
    provides_keys = [
        "hostname",
        "version",
        "vpn_instances",
        "irf",
        "dhcp",
        "lldp",
        "vlans",
        "stp",
        "dhcp_pools",
        "interfaces",
        "static_routes",
        "snmp",
        "ssh",
        "radius",
        "domains",
        "domain_default",
        "roles",
        "local_users",
    ]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析 H3C 无线AC控制器配置文本。

        Returns:
            包含 interfaces, vpn_instances, static_routes 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("Hillstone", "firewall")
class HillstoneFWParser(BaseParser):
    """山石防火墙配置解析器。"""

    template_name = "hillstone_fw.ttp"
    provides_keys = ["vswitches", "vrouter", "zones", "interfaces", "services", "addresses", "rules"]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析山石防火墙配置文本。

        Returns:
            包含 interfaces, zones, rules, addresses 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("Huawei", "switch")
class HuaweiSwitchParser(BaseParser):
    """华为交换机配置解析器。"""

    template_name = "huawei_switch.ttp"
    provides_keys = ["hostname", "version", "vlans", "interfaces", "static_routes", "snmp", "ssh"]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析华为交换机配置文本。

        Returns:
            包含 interfaces, vlans, static_routes 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("Maipu", "switch")
class MaipuSwitchParser(BaseParser):
    """迈普交换机配置解析器。"""

    template_name = "maipu_switch.ttp"
    provides_keys = ["hostname", "version", "vlans", "interfaces", "static_routes", "snmp", "ssh"]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析迈普交换机配置文本。

        Returns:
            包含 interfaces, vlans, static_routes 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


@ParserFactory.register("Ruijie", "switch")
class RuijieSwitchParser(BaseParser):
    """锐捷交换机配置解析器。"""

    template_name = "ruijie_switch.ttp"
    provides_keys = ["hostname", "version", "vlans", "interfaces", "static_routes", "snmp", "ssh"]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析锐捷交换机配置文本。

        Returns:
            包含 interfaces, vlans, static_routes 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))


# device_type 必须小写 firewall：Device.DEVICE_TYPE_CHOICES 只有该值，pipeline 按
# device.device_type 查解析器、分发 Saver，写 "Firewall" 永远匹配不上任何设备
@ParserFactory.register("TopSec", "firewall")
class TopSecFWParser(BaseParser):
    """天融信防火墙配置解析器。"""

    template_name = "topsec_fw.ttp"
    provides_keys = ["hostname", "version", "vlans", "interfaces", "static_routes", "snmp", "ssh"]

    def parse(self, raw_text: str) -> dict[str, Any]:
        """解析天融信防火墙配置文本。

        Returns:
            包含 interfaces, vlans, static_routes 等键的字典
        """
        return _extract_ttp_result(self._run_ttp(raw_text))
