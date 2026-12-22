"""SLS 日志查询（日志服务 SDK）。

日志查询不走 ASAPI 网关，走 ``aliyun-log-python-sdk`` 的 ``LogClient``：endpoint 是日志服务
区域域名（``<region>.log.aliyuncs.com``），Project 作为调用参数传入。凭据仍取
``core.IntegrationConfig`` 里对应账号的 AK/SK。
"""

from typing import Any

from aliyun.log import GetHistogramsRequest, GetLogsRequest, LogClient

from .client import _config

#: SLS GetLogs 单次返回上限（SDK 的 line 参数上限）
MAX_LIMIT = 100


def query_logs(
    account: str,
    endpoint: str,
    project: str,
    logstore: str,
    from_time: int,
    to_time: int,
    query: str = "*",
    limit: int = MAX_LIMIT,
    topic: str | None = None,
    reverse: bool = True,
) -> dict[str, Any]:
    """查询一段时间的日志；超过单批上限时自动按 offset 翻页累积。

    Args:
        account: 阿里云账号名（``prod`` / ``test``）
        endpoint: 日志服务 endpoint；为空时按账号的 region 推导
        project: SLS Project 名称
        logstore: SLS Logstore 名称
        from_time: 起始时间（epoch 秒）
        to_time: 结束时间（epoch 秒）
        query: 查询语句，空串按 ``*`` 处理
        limit: 返回条数，不设上限（超过 :data:`MAX_LIMIT` 时按批翻页）
        topic: 可选日志主题
        reverse: ``True`` 按时间倒序（新→旧）

    Returns:
        ``{logs, total, completed, elapsed_ms}``；``logs`` 每项为 ``{time, contents}``。
        ``completed`` 为 ``False`` 表示结果被 ``limit`` 截断或 SLS 未完整返回。

    Raises:
        django.core.exceptions.ImproperlyConfigured: 阿里云账号未配置
        aliyun.log.LogException: SLS 接口报错
    """
    cfg = _config(account)
    endpoint = endpoint or cfg["endpoints"].get("Sls") or f"{cfg['region']}.log.aliyuncs.com"
    client = LogClient(endpoint, cfg["access_key_id"], cfg["access_key_secret"])
    target = max(limit, 1)
    query = query or "*"

    logs: list[dict[str, Any]] = []
    total = 0
    elapsed_ms = 0
    completed = True
    offset = 0
    while len(logs) < target:
        batch_size = min(MAX_LIMIT, target - len(logs))
        request = GetLogsRequest(
            project=project,
            logstore=logstore,
            fromTime=from_time,
            toTime=to_time,
            topic=topic or None,
            query=query,
            line=batch_size,
            offset=offset,
            reverse=reverse,
        )
        response = client.get_logs(request)
        batch = [{"time": item.get_time(), "contents": item.get_contents()} for item in response.get_logs()]
        logs.extend(batch)
        total = response.get_count()
        elapsed_ms += response.get_elapsed_mills()
        completed = completed and response.is_completed()
        # 本批未打满，或已覆盖命中总数，都不必再翻页
        if len(batch) < batch_size or len(logs) >= total:
            break
        offset += len(batch)

    return {
        "logs": logs,
        "total": total,
        "completed": completed and len(logs) >= total,
        "elapsed_ms": elapsed_ms,
    }


def query_histogram(
    account: str,
    endpoint: str,
    project: str,
    logstore: str,
    from_time: int,
    to_time: int,
    query: str = "*",
    topic: str | None = None,
) -> dict[str, Any]:
    """查询时间范围内按时间分桶的日志条数分布（SLS 直方图）。

    Args:
        account: 阿里云账号名（``prod`` / ``test``）
        endpoint: 日志服务 endpoint；为空时按账号的 region 推导
        project: SLS Project 名称
        logstore: SLS Logstore 名称
        from_time: 起始时间（epoch 秒）
        to_time: 结束时间（epoch 秒）
        query: 查询语句，空串按 ``*`` 处理
        topic: 可选日志主题

    Returns:
        ``{buckets, total, completed}``；``buckets`` 每项为 ``{from, to, count}``。

    Raises:
        django.core.exceptions.ImproperlyConfigured: 阿里云账号未配置
        aliyun.log.LogException: SLS 接口报错
    """
    cfg = _config(account)
    endpoint = endpoint or cfg["endpoints"].get("Sls") or f"{cfg['region']}.log.aliyuncs.com"
    client = LogClient(endpoint, cfg["access_key_id"], cfg["access_key_secret"])
    request = GetHistogramsRequest(
        project=project,
        logstore=logstore,
        fromTime=from_time,
        toTime=to_time,
        topic=topic or None,
        query=query or "*",
    )
    response = client.get_histograms(request)
    buckets = [{"from": item.get_from(), "to": item.get_to(), "count": item.get_count()} for item in response.get_histograms()]
    return {
        "buckets": buckets,
        "total": response.get_total_count(),
        "completed": response.is_completed(),
    }
