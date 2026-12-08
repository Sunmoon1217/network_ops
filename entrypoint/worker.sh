#!/bin/sh
# worker 容器入口：启动 celery worker。无参数或 $1 以 - 开头时追加给默认命令，
# 否则 $1 起视为整条命令；参数来源与并发口径见 handbook/deploy.md。

set -e

# 消费队列由 CELERY_QUEUES 决定（默认主队列 + access_flow；worker-fast 容器注入 CELERY_QUEUES=fast）。
# 节点名可用 CELERY_NODENAME 覆盖：同机多 worker（宿主直跑）必须显式区分，否则
# inspect 名单里两个进程都叫 celery@<主机名>，监控页无法分辨归属。
# 并发固定 2，避免同设备并发入库；子进程按任务数轮换：大设备的整机展开会留下不归还的 RSS。
exec celery -A netops worker \
    -n "${CELERY_NODENAME:-worker@%h}" \
    -Q "${CELERY_QUEUES:-celery,access_flow}" \
    --concurrency="${CELERY_CONCURRENCY:-2}" \
    --max-tasks-per-child="${CELERY_MAX_TASKS_PER_CHILD:-50}" \
    --loglevel="${CELERY_LOGLEVEL:-info}" \
    "$@"
