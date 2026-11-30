"""阿里云各产品 API 调用封装。

每个产品提供 call() 方法，封装：获取 client → 构造 request → 调用 → 解析 JSON。
请求参数通过 ``set_<ParamName>(value)`` 设置，RegionId 默认从 settings 注入。

request_cls 支持两种导入方式：::

    # 方式一（推荐）：从模块取类
    from aliyunsdkecs.request.v20140526.DescribeInstancesRequest import DescribeInstancesRequest
    result = ecs_call("prod", DescribeInstancesRequest, PageSize=50)

    # 方式二（简写）：直接 import 模块，_call 自动取同名类
    from aliyunsdkecs.request.v20140526 import DescribeInstancesRequest
    result = ecs_call("prod", DescribeInstancesRequest, PageSize=50)

Note:
    这些封装走的是产品 endpoint 直连（``get_client`` + 产品 request 类），现场只有
    ASAPI 网关时不可用；出站请求请走 ``AliyunASAPI``。
"""

import json
from types import ModuleType
from typing import Any

from .client import get_client

#: 请求类或其所在模块——aliyunsdkslb 各版本的 request 包有的导出类、有的导出模块
RequestSource = type | ModuleType


def _resolve_class(request_cls: RequestSource):
    """解析 request_cls：若传入的是模块则从中取出同名类。"""
    if isinstance(request_cls, type):
        return request_cls
    # 模块：取与模块名同名的内部类
    name = request_cls.__name__.rsplit(".", 1)[-1]
    cls = getattr(request_cls, name, None)
    if isinstance(cls, type):
        return cls
    raise TypeError(f"无法从 {request_cls} 中解析出请求类（找不到 {name}）")


def _call(account: str, product: str, request_cls: RequestSource, **params) -> dict[str, Any]:
    """通用调用：实例化 request，设置参数，调用并返回解析后的 JSON 字典。

    Args:
        account: 账户名，"prod" 或 "test"
        product: 产品代码，"Ecs" / "Vpc" / "Slb" / "Sls"
        request_cls: 请求类或请求模块（见模块文档）
        **params: 请求参数，key 对应 set_* 方法名（不含 set_ 前缀）。RegionId 未传时自动取 settings 中的值。

    Returns:
        API 响应的解析后 dict，包含 RequestId 与业务字段。
    """
    from core.integrations.config import load_aliyun_config

    client = get_client(account, product)
    cls = _resolve_class(request_cls)
    request = cls()

    # RegionId 自动注入（未显式传入时）
    if "RegionId" not in params:
        params["RegionId"] = load_aliyun_config()["region"]

    for key, value in params.items():
        setter = getattr(request, f"set_{key}", None)
        if setter is not None:
            setter(value)

    response = client.do_action_with_exception(request)
    if not response:
        raise RuntimeError(f"阿里云 {product} API 调用失败：{cls.__name__}，返回空响应")
    return json.loads(response)


# ECS（云服务器）


def ecs_call(account: str, request_cls: RequestSource, **params) -> dict[str, Any]:
    """调用 ECS API（用法见模块文档）。"""
    return _call(account, "Ecs", request_cls, **params)


def vpc_call(account: str, request_cls: RequestSource, **params) -> dict[str, Any]:
    """调用 VPC API（含 VSwitch）。"""
    return _call(account, "Vpc", request_cls, **params)


def slb_call(account: str, request_cls: RequestSource, **params) -> dict[str, Any]:
    """调用 SLB API。"""
    return _call(account, "Slb", request_cls, **params)


def sls_call(account: str, request_cls: RequestSource, **params) -> dict[str, Any]:
    """调用 SLS API。"""
    return _call(account, "Sls", request_cls, **params)
