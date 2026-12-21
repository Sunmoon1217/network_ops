"""采集阶段日志公共件：开始 / 完成两行、计数、上下文、同步与异步、异常原样上抛。"""

import asyncio
import logging

import pytest

from netops.observability import collect_stage, collect_stage_log


def _messages(caplog):
    return [record.getMessage() for record in caplog.records if record.name == "netops.observability"]


def test_collect_stage_logs_start_and_summary(caplog):
    caplog.set_level(logging.INFO, logger="netops.observability")
    with collect_stage("阿里云 SLB 逐实例采集", account="prod/主账号", empty="") as stats:
        stats.ok += 2
        stats.failed += 1
        stats.extra["instances"] = 3

    messages = _messages(caplog)
    assert messages[0] == "阿里云 SLB 逐实例采集 开始: account=prod/主账号"
    assert messages[1].startswith("阿里云 SLB 逐实例采集 完成: ")
    assert "account=prod/主账号 ok=2 failed=1 instances=3 elapsed=" in messages[1]


def test_collect_stage_skips_completion_on_error(caplog):
    caplog.set_level(logging.INFO, logger="netops.observability")
    with pytest.raises(RuntimeError, match="boom"):
        with collect_stage("失败阶段", account="prod"):
            raise RuntimeError("boom")

    messages = _messages(caplog)
    assert messages == ["失败阶段 开始: account=prod"]


def test_collect_stage_log_decorator_sync(caplog):
    caplog.set_level(logging.INFO, logger="netops.observability")

    @collect_stage_log("采集实例", ctx=("account",), summary=lambda result: {"instances": len(result)})
    def sync_probe(account, prune=False):
        """docstring"""
        return ["lb-1", "lb-2"]

    assert sync_probe.__name__ == "sync_probe"
    assert sync_probe("prod/主账号") == ["lb-1", "lb-2"]
    messages = _messages(caplog)
    assert messages[0] == "采集实例 开始: account=prod/主账号"
    assert messages[1].startswith("采集实例 完成: account=prod/主账号 ok=1 failed=0 instances=2 elapsed=")


def test_collect_stage_log_decorator_async(caplog):
    caplog.set_level(logging.INFO, logger="netops.observability")

    @collect_stage_log("异步采集", ctx=("source",))
    async def gather(source):
        await asyncio.sleep(0)
        return 3

    assert asyncio.run(gather("zabbix")) == 3
    messages = _messages(caplog)
    assert messages[0] == "异步采集 开始: source=zabbix"
    assert messages[1].startswith("异步采集 完成: source=zabbix ok=1 failed=0 elapsed=")


def test_collect_stage_log_decorator_keeps_error(caplog):
    caplog.set_level(logging.INFO, logger="netops.observability")

    @collect_stage_log("异常阶段", ctx=("account",))
    def fail(account):
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        fail("prod")
    assert _messages(caplog) == ["异常阶段 开始: account=prod"]
