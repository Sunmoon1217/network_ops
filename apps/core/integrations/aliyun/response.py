"""ASAPI 网关应答的信封解包。

网关把业务应答包在 ``asapiSuccess`` / ``code`` / ``message`` 信封里，**业务失败也回 HTTP 200**，
所以「拿到 dict」不等于「调用成功」：不校验就会把失败读成空数据，``--prune`` 同步会据此误删
资产表。复杂链路与取舍见 handbook/integrations.md「阿里云通道」。
"""

from typing import Any

from core.integrations.errors import IntegrationConnectionError


def unwrap_asapi_payload(payload: Any, action: str = "") -> dict[str, Any]:
    """剥掉 ASAPI 信封，返回业务 dict。

    Args:
        payload: 网关应答解析后的对象；非 dict 直接报错
        action: 出错时补进异常文案的 API 动作名，可为空

    Returns:
        原 payload（信封字段是平铺在业务字段旁的，无需真的删键）。

    Raises:
        RuntimeError: ``asapiSuccess`` 为假（带上网关给的 code / message）。
            信封字段缺失时放行——不同网关版本信封不一致，不能因为少个字段就拒掉正常应答。
    """
    if payload is None:
        raise IntegrationConnectionError(f"阿里云 ASAPI 调用失败：{action or '未知动作'}，返回空响应")
    if not isinstance(payload, dict):
        raise IntegrationConnectionError(f"阿里云 ASAPI 调用失败：{action or '未知动作'}，应答不是字典（{type(payload).__name__}）")

    success = payload.get("asapiSuccess")
    if success is not None and not success:
        detail = payload.get("message") or payload.get("Message") or payload.get("asapiErrorMessage") or payload
        code = payload.get("code") or payload.get("Code") or ""
        raise IntegrationConnectionError(f"阿里云 ASAPI 调用失败：{action or '未知动作'}，code={code}，message={detail}")
    return payload
