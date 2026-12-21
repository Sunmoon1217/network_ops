"""Celery 任务包：任务壳层，按域拆子模块。

任务体只做投递拓扑、阶段状态回写与失败口径；业务实现在 ``ingest/pipeline.py``、
``ingest/services/`` 与 ``ingest/collectors/``。任务名是显式 ``name=``（settings 常量
或字面量），与子模块路径解耦；子模块在这里全部显式 import，保证任务注册齐全。
"""

from .aliyun_slb import (
    collect_aliyun_slb_acls,
    collect_aliyun_slb_certificates,
    collect_aliyun_slb_group_detail,
    collect_aliyun_slb_instance_backends,
    collect_aliyun_slb_instance_health_rules,
    collect_aliyun_slb_instances,
    collect_aliyun_slb_listener_detail,
    collect_aliyun_slb_listeners,
    collect_aliyun_slb_server_groups,
    sync_aliyun_slb,
)
from .config_import import run_config_parse_stage, run_config_storage_stage
from .dashboard import collect_dashboard, refresh_link_cache_task, write_dashboard
from .inspection import (
    dispatch_inspection,
    inspection_tick,
    prune_inspection,
    run_inspection_collect_stage,
    run_inspection_prune_stage,
    run_inspection_write_stage,
)
from .workflow import run_collection_stage, run_parsing_stage, run_storage_stage

__all__ = [
    "collect_aliyun_slb_acls",
    "collect_aliyun_slb_certificates",
    "collect_aliyun_slb_group_detail",
    "collect_aliyun_slb_instance_backends",
    "collect_aliyun_slb_instance_health_rules",
    "collect_aliyun_slb_instances",
    "collect_aliyun_slb_listener_detail",
    "collect_aliyun_slb_listeners",
    "collect_aliyun_slb_server_groups",
    "collect_dashboard",
    "dispatch_inspection",
    "inspection_tick",
    "prune_inspection",
    "refresh_link_cache_task",
    "run_collection_stage",
    "run_config_parse_stage",
    "run_config_storage_stage",
    "run_inspection_collect_stage",
    "run_inspection_prune_stage",
    "run_inspection_write_stage",
    "run_parsing_stage",
    "run_storage_stage",
    "sync_aliyun_slb",
    "write_dashboard",
]
