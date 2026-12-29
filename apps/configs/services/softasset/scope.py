"""归并判定用的设备查询（configs → assets 的唯一依赖点）。

``build.py`` 保持零外部 import（AST 边界测试钉住），外网设备集合与设备环境由
调用方查好注入；本模块只做「分组 / 安全区 → 设备 id 映射」的一次只读查询。
"""

from assets.models import DeviceGroupMember
from assets.services.environment import device_environments as _device_environments
from core import config


def external_gtm_device_ids() -> set[int]:
    """外网 GTM 设备 id 集合：运行级配置 ``NETOPS_EXTERNAL_GTM_GROUP``（默认「外网GTM」）分组的成员。

    名单内 = 外网，其余 = 内网；分组未建时为空集（全部按内网）。
    """
    return set(DeviceGroupMember.objects.filter(group__name=config.get_str("NETOPS_EXTERNAL_GTM_GROUP")).values_list("device_id", flat=True))


def device_environments() -> dict[int, str]:
    """设备 id → 环境：安全区名为测试区（运行级配置 ``NETOPS_TEST_SECURITY_ZONE``）为 test，其余为 prod。"""
    return _device_environments()
