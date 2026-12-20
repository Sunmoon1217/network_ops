"""SLS 日志查询（日志服务 SDK）。

与 ``products.py`` 的产品 API 直连不同，日志查询走 ``aliyun-log-python-sdk`` 的
``LogClient``：endpoint 是日志服务区域域名（``<region>.log.aliyuncs.com``），
Project 作为调用参数传入。凭据仍取 ``core.IntegrationConfig`` 里对应账号的 AK/SK。
"""

from typing import Any

from aliyun.log import GetLogsRequest, LogClient

from .client import _account_config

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
    limit: int = 100,
    topic: str | None = None,
    reverse: bool = True,
) -> dict[str, Any]:
    """查询一段时间的日志。

    Args:
        account: 阿里云账号，复合键 ``云/账号``（如 ``prod/主账号``）或旧云名（取该云默认凭证）
        endpoint: 日志服务 endpoint；为空时按账号的 region 推导
        project: SLS Project 名称
        logstore: SLS Logstore 名称
        from_time: 起始时间（epoch 秒）
        to_time: 结束时间（epoch 秒）
        query: 查询语句，空串按 ``*`` 处理
        limit: 返回条数，上限 :data:`MAX_LIMIT`
        topic: 可选日志主题
        reverse: ``True`` 按时间倒序（新→旧）

    Returns:
        ``{logs, total, completed, elapsed_ms}``；``logs`` 每项为 ``{time, contents}``。

    Raises:
        django.core.exceptions.ImproperlyConfigured: 阿里云账号未配置
        aliyun.log.LogException: SLS 接口报错
    """
    cfg = _account_config(account)
    endpoint = endpoint or cfg["endpoints"].get("Sls") or f"{cfg['region']}.log.aliyuncs.com"
    client = LogClient(endpoint, cfg["access_key_id"], cfg["access_key_secret"])
    request = GetLogsRequest(
        project=project,
        logstore=logstore,
        fromTime=from_time,
        toTime=to_time,
        topic=topic or None,
        query=query or "*",
        line=min(max(limit, 1), MAX_LIMIT),
        reverse=reverse,
    )
    response = client.get_logs(request)
    logs = [{"time": item.get_time(), "contents": item.get_contents()} for item in response.get_logs()]
    return {
        "logs": logs,
        "total": response.get_count(),
        "completed": response.is_completed(),
        "elapsed_ms": response.get_elapsed_mills(),
    }
