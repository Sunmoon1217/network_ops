"""fast 队列与入口脚本契约：路由集合、worker 入口、双部署路径三处对账。

fast 队列只承载 beat 周期心跳（探活 / 大屏 / 巡检），由 worker-fast 专门消费；
路由加错会让心跳混进慢队列（被挤占）或慢任务混进 fast（并发 2 被堵死）。
queue_monitor 的队列名从 CELERY_TASK_ROUTES 自动推导，fast 队列无需单独注册监控。
"""

import re

from django.conf import settings

from analysis.monitor.queue import queue_names

WORKER_SH = settings.BASE_DIR / "docker" / "entrypoint" / "worker.sh"
DEPLOY_HOST_SH = settings.BASE_DIR / "scripts" / "deploy-host.sh"
COMPOSE_YML = settings.BASE_DIR / "docker" / "compose.yml"

FAST_ROUTES = {
    settings.INTEGRATION_PROBE_TASK,
    settings.DASHBOARD_COLLECT_TASK,
    settings.DASHBOARD_LINK_CACHE_TASK,
    settings.DASHBOARD_WRITE_TASK,
    settings.INSPECTION_TICK_TASK,
    settings.INSPECTION_PRUNE_TASK,
}


def _routes_to(queue: str) -> set[str]:
    return {task for task, route in settings.CELERY_TASK_ROUTES.items() if route.get("queue") == queue}


def _cmd(name: str) -> str:
    """只取指定函数体，避免被别的服务函数里的同名命令干扰。"""
    text = DEPLOY_HOST_SH.read_text(encoding="utf-8")
    return text.split(f"{name}() {{")[1].split("\n}")[0]


def test_fast_queue_routes_cover_beat_heartbeat_tasks():
    """fast 队列 = 六个周期心跳 / 采集任务；access_flow 不在 fast，互不掺队。"""
    assert _routes_to("fast") == FAST_ROUTES
    assert settings.ACCESS_FLOW_TASK not in FAST_ROUTES
    assert settings.ACCESS_FLOW_TASK in _routes_to("access_flow")


def test_queue_monitor_picks_up_fast_queue():
    """queue_names 从 CELERY_TASK_ROUTES 自动推导，fast 队列必须自动纳入监控。"""
    assert "fast" in queue_names()


def test_worker_entrypoint_queues_come_from_env():
    """worker 入口的 -Q 由 CELERY_QUEUES 决定（默认主队列 + access_flow），worker-fast 靠 env 覆盖。"""
    text = WORKER_SH.read_text(encoding="utf-8")
    assert '-Q "${CELERY_QUEUES:-celery,access_flow}"' in text


def test_compose_runs_dedicated_fast_worker():
    """compose 必须有 worker-fast 服务：注入 CELERY_QUEUES=fast 且与 worker 共用入口脚本。"""
    text = COMPOSE_YML.read_text(encoding="utf-8")
    services = re.split(r"\n  (?=[a-z][a-z0-9-]*:)", text)
    block = next(s for s in services if s.lstrip().startswith("worker-fast:"))
    assert "CELERY_QUEUES: fast" in block
    assert "worker.sh" in block


def test_deploy_host_registers_worker_fast():
    """宿主路径同构：SERVICES 注册 worker-fast，cmd_worker_fast 只消费 fast 队列。"""
    text = DEPLOY_HOST_SH.read_text(encoding="utf-8")
    assert '"worker-fast"' in text
    assert "cmd_worker_fast ;;" in text

    worker_fast = _cmd("cmd_worker_fast")
    assert "-Q fast" in worker_fast
    assert "--max-tasks-per-child" in worker_fast

    # worker 与容器入口同构：队列同样可被 CELERY_QUEUES 覆盖
    assert '-Q "${CELERY_QUEUES:-celery,access_flow}"' in _cmd("cmd_worker")
