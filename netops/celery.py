"""Celery 配置"""

import asyncio
import logging
import os

from celery import Celery
from celery.signals import after_setup_logger, after_setup_task_logger, setup_logging, worker_process_init, worker_process_shutdown

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "netops.settings")

app = Celery("netops")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

logger = logging.getLogger(__name__)

#: 访问流预期等待异常（与 analysis.tasks 中的类名对应）：Celery 的 LOG_RETRY 在 INFO 级逐次打，
#: 积压期间每个任务每 2 秒一行会刷屏。只压这类预期等待，真实异常重试仍保留。
_EXPECTED_RETRY_MARKERS = ("BackpressureWaitError", "DeviceBusyWaitError")


class ExpectedRetryLogFilter(logging.Filter):
    """压掉访问流背压 / 设备锁等待的 Celery retry 行。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != "celery.app.trace":
            return True
        message = record.getMessage()
        return not ("retry:" in message and any(marker in message for marker in _EXPECTED_RETRY_MARKERS))


def _install_expected_retry_filter() -> None:
    trace_logger = logging.getLogger("celery.app.trace")
    if not any(isinstance(existing, ExpectedRetryLogFilter) for existing in trace_logger.filters):
        trace_logger.addFilter(ExpectedRetryLogFilter())


_install_expected_retry_filter()


@setup_logging.connect
def _configure_logging(**_: object) -> None:
    """日志配置权整个交还 Django ``LOGGING``。

    celery 默认会 hijack root logger 另装一份 handler，业务 logger propagate=True 时被
    「项目 handler + celery root handler」各打一次，worker 日志每条重复两遍（两种格式）。
    只要存在 ``setup_logging`` 接收器，celery 就完全跳过自己的日志配置；这里用
    ``disable_existing_loggers=False``，避免 ``worker_process_init`` 后子进程重新 setup 时
    把已建好的 logger（含 ``celery.app.trace`` 上的 ``ExpectedRetryLogFilter``）禁用掉。
    """
    import logging.config

    from django.conf import settings

    config = dict(settings.LOGGING)
    config["disable_existing_loggers"] = False
    logging.config.dictConfig(config)


@after_setup_logger.connect
@after_setup_task_logger.connect
@worker_process_init.connect
def _reinstall_expected_retry_filter(**_: object) -> None:
    """Celery 自己的日志配置/prefork 子进程初始化后重挂过滤器（应用启动时装的那份可能被替换）。"""
    _install_expected_retry_filter()


@worker_process_shutdown.connect
def _release_integrations(**_: object) -> None:
    """prefork 子进程退出时释放外部 client（Zabbix 的 session 此前泄漏到进程退出）。

    单例是**进程内**的：ASGI worker 与每个 Celery 子进程各持一份，所以两处都要挂释放钩子
    （ASGI 侧在 ``netops/asgi.py`` 的 lifespan，这里管 Celery 子进程）。

    释放本身是异步的（登出 + ``ClientSession.close()``），而 Celery 的收尾阶段没有运行中的
    事件循环——这里另起一个**只做释放**的短循环。任何异常都吞掉：收尾失败不该影响 worker 退出，
    ``release_all`` 内部也已经对单个 provider 失败做了隔离。
    """
    from core.integrations import release_all

    try:
        asyncio.run(release_all())
    except Exception:
        logger.exception("Celery 子进程释放集成实例失败")
