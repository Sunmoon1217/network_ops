#!/bin/sh
# consumer 容器入口：启动访问流消费者（唯一启动命令，无可调参数）。
# AccessFlow 的唯一写者，全机只能跑一个实例；见 handbook/analysis.md。

set -e

# 心跳键 access_flow:heartbeat 由消费循环每轮盖章，TTL 300s。
# -u 不能省：stdout 接 docker logs 管道时 Python 块缓冲，启动行/消费日志会卡住不落盘
exec python -u manage.py access_flow_consumer "$@"
