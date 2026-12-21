"""按名称表调用各产品 API：``<product>_call(account, aliyunapi.<产品>.<动作>, **params)``。

出站一律走 ASAPI 网关（``AliyunASAPI``），不再有产品 endpoint 直连；``RegionId`` 未显式传入
时由通道按配置注入。参数值须是标量或已按阿里云口径展平的键（``Tag.1.Key``）——网关侧没有
产品 SDK 的 RepeatList 展平逻辑。见 handbook/integrations.md「阿里云通道」。
"""

from typing import Any

from .client import AliyunASAPI, ApiSpec


def _call(account: str, product: str, spec: ApiSpec, **params: Any) -> dict[str, Any]:
    """校验名称表项归属后交给 ASAPI 通道。

    Args:
        account: 账号名（``prod`` / ``test``）
        product: 本封装的产品代码，拦住「``slb_call`` 传了 Vpc 的名称表项」这类错配
        spec: 名称表项 ``aliyunapi.<产品>.<动作>``
        **params: API 业务参数

    Returns:
        网关应答的业务 dict。

    Raises:
        ValueError: 名称表项与封装产品不符
        django.core.exceptions.ImproperlyConfigured: 账号或 ASAPI 网关地址未配置
        RuntimeError: 调用失败（传输异常或网关业务失败）
    """
    if spec.product != product:
        raise ValueError(f"{product} 调用不能传 {spec.product} 的 API 名称：{spec.action}")
    return AliyunASAPI(account).call(spec, **params)


# ECS（云服务器）


def ecs_call(account: str, spec: ApiSpec, **params: Any) -> dict[str, Any]:
    """调用 ECS API（用法见模块文档）。"""
    return _call(account, "Ecs", spec, **params)


def vpc_call(account: str, spec: ApiSpec, **params: Any) -> dict[str, Any]:
    """调用 VPC API（含 VSwitch 与路由表）。"""
    return _call(account, "Vpc", spec, **params)


def slb_call(account: str, spec: ApiSpec, **params: Any) -> dict[str, Any]:
    """调用 SLB API。"""
    return _call(account, "Slb", spec, **params)
