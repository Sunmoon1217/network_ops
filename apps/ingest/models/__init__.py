"""ingest 模型包：本文件只做 re-export，模型定义在 ``link`` / ``dashboard`` /
``inspection`` 子模块；``from ingest.models import X`` 与 ``app_label``（``operator``）
保持不变。

``dashboard`` / ``inspection`` 两个子模块 2026-12 从 analysis 迁入：大屏供数与巡检
的采集、写库、读接口自此在 ingest 自洽（原 ``analysis_*`` 表经迁移重命名为
``operator_*``，历史迁移不动）。不能同时留 ``models.py`` 与 ``models/``：
包优先，单文件会被静默忽略。
"""

from .dashboard import CollectionRun, DashboardMetric, ItsmCase, MetricSample, RuntimeMonitor
from .inspection import InspectionConfig, InspectionMetricDaily, InspectionRun, InspectionSample, InspectionTarget
from .link import LinkPanel, LinkScope, LinkTarget

__all__ = [
    "LinkScope",
    "LinkPanel",
    "LinkTarget",
    "DashboardMetric",
    "MetricSample",
    "ItsmCase",
    "CollectionRun",
    "RuntimeMonitor",
    "InspectionConfig",
    "InspectionTarget",
    "InspectionSample",
    "InspectionMetricDaily",
    "InspectionRun",
]
