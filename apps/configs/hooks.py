"""配置快照解析入库钩子。

``configs`` 不许 import ``ingest``，所以后台新建 DeviceConfig 后的任务投递由 ingest 在
``ready()`` 里注册实现（与 ``core.repo.register_hash_remapper`` 同一手法）。
"""

from collections.abc import Callable
from typing import Any

_ingestor: Callable[[Any], Any] | None = None


def register_device_config_ingestor(ingestor: Callable[[Any], Any]) -> None:
    """由 ingest 注册：接收新建的 DeviceConfig 并投递解析入库任务。"""
    global _ingestor
    _ingestor = ingestor


def ingest_new_device_config(device_config) -> None:
    """新建快照后调用；未注册实现时静默跳过。"""
    if _ingestor is not None:
        _ingestor(device_config)
