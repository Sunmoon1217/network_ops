"""ASAPI 应答解包：``asapiSuccess`` 信封校验。

信封与产品字段在同一层 dict（``asapiSuccess`` / ``message`` 与 ``LoadBalances`` 等并存），
产品键与信封键不冲突，校验通过后本体原样返回、不剥键。
"""

from typing import cast


class AsapiResponse:
    """ASAPI 信封校验：无响应 / 非 dict / 缺 ``asapiSuccess`` / 为假（带回 message）都抛 ``ValueError``。"""

    def __init__(self, response):
        if response is None:
            raise ValueError("无响应")
        if not isinstance(response, dict):
            raise ValueError("响应对象类型不是字典")
        resp_success = response.get("asapiSuccess", None)
        if resp_success is None:
            raise ValueError("ASAPI 应答缺少 asapiSuccess 信封字段")
        if not cast(bool, resp_success):
            raise ValueError(f"{response['message']}")
        self.response = response


def asapi_payload(response) -> dict:
    """校验 ``asapiSuccess`` 信封后返回产品响应本体。

    Args:
        response: ``AliyunASAPI.call`` 拿到的解析后 dict

    Raises:
        ValueError: 无响应 / 非 dict / 缺 ``asapiSuccess`` / ``asapiSuccess`` 为假
    """
    return AsapiResponse(response).response
