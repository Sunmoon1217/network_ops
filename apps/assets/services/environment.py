"""环境判定：归并软资产时按来源划生产 / 测试。

- 设备（LTM / GTM 配置来源）：安全区名等于运行级配置 ``NETOPS_TEST_SECURITY_ZONE``
  （默认「测试区」）为测试，其余（含未设安全区）为生产；设备不落环境字段。
- 云账号（阿里云 SLB 配置来源）：凭证的 ``resource_set``（资源集）名含「测试」或为
  ``test`` 为测试，其余为生产。

规则见 handbook/assets.md「软资产归并」。
"""

from __future__ import annotations

from assets.models import ENV_PROD, ENV_TEST, Device
from core import config


def test_security_zone_name() -> str:
    """测试区名称：运行级配置 ``NETOPS_TEST_SECURITY_ZONE``。"""
    return config.get_str("NETOPS_TEST_SECURITY_ZONE").strip()


def environment_for_security_zone(zone_name: str | None) -> str:
    """设备安全区名 → 环境：等于测试区名为测试，其余（含空）为生产。"""
    name = (zone_name or "").strip()
    return ENV_TEST if name and name == test_security_zone_name() else ENV_PROD


def environment_for_resource_set(resource_set: str | None) -> str:
    """云账号资源集名 → 环境：名称含「测试」或为 ``test`` 为测试，其余为生产。"""
    name = (resource_set or "").strip()
    normalized = name.casefold()
    return ENV_TEST if normalized and ("测试" in name or normalized == "test") else ENV_PROD


def device_environments() -> dict[int, str]:
    """全部设备 id → 环境（一次查询；无安全区的设备按生产）。"""
    zone_name = test_security_zone_name()
    environments: dict[int, str] = {}
    for device_id, zone in Device.objects.values_list("id", "security_zone__name"):
        normalized = (zone or "").strip()
        environments[device_id] = ENV_TEST if normalized and normalized == zone_name else ENV_PROD
    return environments
