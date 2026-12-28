"""分析域模型包：本文件只做 re-export，模型定义在子模块。

子模块有 ``accessflow`` / ``alarm`` / ``internet``；``from analysis.models import X``
与 ``app_label`` 保持不变。

``InternetAnalysis``（按设备缓存）2026-12 随分析改资产驱动删除，同月改由
``InternetSoftRow``（软资产大表快照）承担落库。
大屏供数与巡检的模型 2026-12 迁入 ``ingest.models``（analysis → ingest 方向合法，
需要读供数表时从那里 import）。

不能同时留 ``models.py`` 与 ``models/``：包优先，单文件会被静默忽略。
"""

from .accessflow import AccessFlow, AccessFlowHit, AccessFlowPolicy, flow_key_hash
from .alarm import Alarm
from .internet import InternetSoftRow

__all__ = [
    "AccessFlow",
    "AccessFlowHit",
    "AccessFlowPolicy",
    "flow_key_hash",
    "Alarm",
    "InternetSoftRow",
]
