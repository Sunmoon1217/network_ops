"""资产域模型包：本文件**只做 re-export**，模型定义在子模块（见 handbook/assets.md）。

不能同时留 ``models.py`` 与 ``models/``：包优先，单文件会被静默忽略。
"""

from .access import (
    ACCESS_CI_TYPES,
    ACCESS_TYPE_CHOICES,
    AUTH_TYPE_CHOICES,
    DEFAULT_PORTS,
    PURPOSE_CHOICES,
    AccessType,
    AssetAccess,
)
from .ci import (
    CI_TYPE_CHOICES,
    PHYSICAL_TYPES,
    SOFT_TYPES,
    ApplicationService,
    CIType,
    ConfigurationItem,
    DatabaseInstance,
    PhysicalServer,
    VirtualMachine,
    _CIExtension,
)
from .cloud import AliyunVPC, AliyunVRouterTable, AliyunVSwitch
from .dcim import (
    Cabinet,
    DataCenter,
    Room,
    SecurityZone,
)
from .device import (
    Device,
    DeviceGroup,
    DeviceGroupMember,
    DeviceModel,
    ServerOwner,
    Vendor,
)
from .ipam import (
    IPAddress,
    Subnet,
    SubnetUsageLog,
    Tag,
)
from .registry import CI_OBJECT_CHOICES, CIObjectLink, CIObjectType
from .relations import (
    CI_RELATION_CHOICES,
    CIRelationship,
    CIRelationType,
)
from .soft_assets import (
    DomainAsset,
    LoadBalancerService,
)
from .topology import Topology

__all__ = [
    "ACCESS_CI_TYPES",
    "ACCESS_TYPE_CHOICES",
    "AUTH_TYPE_CHOICES",
    "DEFAULT_PORTS",
    "PURPOSE_CHOICES",
    "AccessType",
    "AssetAccess",
    "CI_TYPE_CHOICES",
    "PHYSICAL_TYPES",
    "SOFT_TYPES",
    "ApplicationService",
    "CIType",
    "ConfigurationItem",
    "DatabaseInstance",
    "PhysicalServer",
    "VirtualMachine",
    "_CIExtension",
    "AliyunVPC",
    "AliyunVRouterTable",
    "AliyunVSwitch",
    "Cabinet",
    "DataCenter",
    "Device",
    "DeviceGroup",
    "DeviceGroupMember",
    "DeviceModel",
    "IPAddress",
    "Room",
    "SecurityZone",
    "ServerOwner",
    "Subnet",
    "SubnetUsageLog",
    "Tag",
    "Topology",
    "Vendor",
    "CI_RELATION_CHOICES",
    "CIRelationType",
    "CIRelationship",
    "CIObjectLink",
    "CIObjectType",
    "CI_OBJECT_CHOICES",
    "DomainAsset",
    "LoadBalancerService",
]
