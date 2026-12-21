"""外部连接异常：可预期的缺失 / 连接失败，任务层只记日志、不打 traceback。

口径见 handbook/integrations.md「异常与日志口径」：
``is_integration_error`` 为真的异常在任务壳层只记一行 ERROR 并落失败记录，
其它异常仍按未预期故障记录 traceback 并上抛。
"""

from __future__ import annotations


class IntegrationError(RuntimeError):
    """外部连接不可用（缺失 / 连接失败）的统一基类。"""


class IntegrationConnectionError(IntegrationError):
    """外部连接调用失败（网络 / 超时 / 网关 / 认证）。"""


class IntegrationUnavailableError(IntegrationError):
    """外部连接健康状态异常时抛出，让采集 / 巡检任务快速失败。"""


def is_integration_error(exc: BaseException) -> bool:
    """判断异常是否属于外部连接缺失或连接失败（任务层只记日志、不打 traceback）。"""
    from django.core.exceptions import ImproperlyConfigured

    # OSError 覆盖 ConnectionError / TimeoutError 与 aiohttp 的 socket 错误；
    # ImproperlyConfigured 覆盖各通道「未配置」；LookupError 覆盖未注册 provider。
    return isinstance(exc, (IntegrationError, ImproperlyConfigured, LookupError, OSError))
