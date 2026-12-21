"""链路带宽直取 Zabbix → Redis 缓存（**不落库**）。

只做链路：设备状态与 Autotask 工单 / SLB / 巡检仍走原来的
``collect_dashboard → write_dashboard`` 落库链。这里是另一条只读链：

    database (ingest 链路采集目标表) → queries.link_history（并发）→ 3 分钟分桶 → SET dashboard:link:series

缓存 value 是「完整窗口结果 + 脱敏展示字段」，同步的读接口只 ``GET`` 这一个 key，
所以不存在读放大，也不需要处理同步 / 异步混用。Zabbix 抖动时保留上一份缓存
（TTL 大于刷新周期）；全部链路失败抛 :class:`LinkCollectionError`——管理命令非零退出，
Celery 任务捕获它只记一条 ERROR 并返回 ``status=failed``（不 raise，避免 180s 一轮刷屏）。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from logging import getLogger
from typing import Any

import redis
from asgiref.sync import sync_to_async
from django.conf import settings
from django.utils import timezone

from core import config as runtime_config
from netops.observability import collect_stage_log

from .link_config import LinkConfig, LinkTarget, load_links_config
from .zabbix import queries

logger = getLogger(__name__)

# 采样按 3 分钟对齐（与旧采集器 _aligned_now 的口径一致）
BUCKET_SECONDS = 180

# 健康度阈值：使用率超过该百分比（%）的采样记为不健康（口径见 handbook/dashboard.md「链路健康度」）
HEALTH_THRESHOLD = 90


def _health_summary(buckets: dict[int, dict[str, dict[str, float]]], config: LinkConfig) -> dict[str, Any]:
    """健康度汇总：1 - (使用率 > 阈值的采样数 / 全部采样数)，总量 + 按 link_type 分组。

    每个链路每个桶一个 max 合并值（进出方向多监控项已取 max），分母即「链路数量 ×
    每个链路的指标数量」，各链路的桶数可以不等，总量按 Σ 分链路求和；``by_type``
    覆盖 enabled target 的全部类型（无样本的类型 total=0、health=None，前端显示 --）。
    """
    type_of = {(target.scope, target.subject): target.link_type for target in config.enabled_targets()}
    by_type: dict[str, list[int]] = {link_type: [0, 0] for link_type in set(type_of.values())}
    over = total = 0
    links: set[tuple[str, str]] = set()
    for bucket in buckets.values():
        for scope, subjects in bucket.items():
            for subject, value in subjects.items():
                slot = by_type.get(type_of.get((scope, subject), ""))
                if slot is None:
                    continue
                links.add((scope, subject))
                total += 1
                slot[1] += 1
                if value > HEALTH_THRESHOLD:
                    over += 1
                    slot[0] += 1

    def ratio(bad: int, count: int) -> float | None:
        return round(1 - bad / count, 4) if count else None

    return {
        "health": ratio(over, total),
        "over": over,
        "total": total,
        "links": len(links),
        "by_type": {key: {"health": ratio(o, t), "over": o, "total": t} for key, (o, t) in sorted(by_type.items())},
    }


class LinkCollectionError(RuntimeError):
    """全部链路采集失败（一条都没成）。

    继承 ``RuntimeError`` 保持既有调用方（管理命令的 ``except Exception``）不用改；
    单独成类是为了让 worker 日志里能一眼分辨「外部数据源整体不可用」与真正的编码错误。
    """


def _redis_client():
    return redis.from_url(settings.REDIS_URL, socket_timeout=10, socket_connect_timeout=5)


def _bucket(clock: int) -> int:
    return clock - clock % BUCKET_SECONDS


def _time_label(clock: int) -> str:
    """unix clock → 本地时区 ``HH:MM``（与旧 _linechart_rows 的时间轴一致）。"""
    return timezone.localtime(datetime.fromtimestamp(clock, tz=UTC)).strftime("%H:%M")


async def build_link_payload(
    config: LinkConfig,
    *,
    window_hours: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """并发取所有启用链路的历史样本，按 3 分钟桶聚合，返回可 JSON 序列化的完整结果。

    窗口小时数是运行时参数：协程里读库要走 ``sync_to_async``（Django 禁止异步上下文
    里同步查库，生产与测试同规矩）。
    """
    hours = window_hours or await sync_to_async(runtime_config.get_int)("DASHBOARD_LINK_WINDOW_HOURS")
    current = now or timezone.now()
    end = int(current.timestamp())
    start = end - hours * 3600

    enabled = config.enabled_targets()
    results = await asyncio.gather(
        *(queries.link_history(target.host, target.ifname, time_from=start, time_till=end) for target in enabled),
        return_exceptions=True,
    )

    # bucket → scope → subject → 该桶内多监控项的 max（与旧 link_peak 的取 max 口径一致）
    buckets: dict[int, dict[str, dict[str, float]]] = {}
    failures: list[tuple[LinkTarget, BaseException]] = []
    for target, result in zip(enabled, results, strict=True):
        if isinstance(result, BaseException):
            failures.append((target, result))
            continue
        for clock, value in result:
            if clock < start or clock > end:
                continue
            scope_data = buckets.setdefault(_bucket(clock), {}).setdefault(target.scope, {})
            previous = scope_data.get(target.subject)
            scope_data[target.subject] = value if previous is None else max(previous, value)

    # 全部失败才抛（单条失败只 warning）；异常消息里带每个 target 的原因，
    # from None 去掉 asyncio 异常链，避免 180s 一轮刷屏。处理见 handbook/analysis.md
    if enabled and len(failures) == len(enabled):
        detail = "; ".join(f"{target.scope}/{target.subject}: {type(exc).__name__}: {exc}" for target, exc in failures)
        raise LinkCollectionError(f"全部 {len(failures)} 条链路采集失败 —— {detail}") from None

    for target, exc in failures:
        logger.warning("链路历史采集失败: %s/%s, err=%s", target.scope, target.subject, exc)

    return {
        **config.meta(),
        "window_hours": hours,
        "refreshed_at": current.isoformat(),
        "health": _health_summary(buckets, config),
        "points": [{"time": _time_label(bucket), "data": buckets[bucket]} for bucket in sorted(buckets)],
    }


@collect_stage_log(
    "大屏链路缓存采集",
    summary=lambda summary: {"points": summary["points"], "targets": summary["targets"]},
)
def refresh_link_cache(config: LinkConfig | None = None, *, client=None) -> dict[str, Any]:
    """同步入口：采集 → ``SET dashboard:link:series``（带 TTL），返回写入摘要。

    Celery 任务、管理命令、beat 启动钩子共用这一个函数，避免三处逻辑分叉。
    全部链路失败时抛 :class:`LinkCollectionError`（不写缓存，旧值靠 TTL 继续服务）。
    """
    config = config or load_links_config()
    payload = asyncio.run(build_link_payload(config))
    raw = json.dumps(payload, ensure_ascii=False)
    (client or _redis_client()).set(settings.DASHBOARD_LINK_CACHE_KEY, raw, ex=runtime_config.get_int("DASHBOARD_LINK_CACHE_TTL"))
    summary = {
        "points": len(payload["points"]),
        "targets": len(payload["targets"]),
        "refreshed_at": payload["refreshed_at"],
    }
    return summary


def read_link_cache(*, client=None) -> dict[str, Any] | None:
    """读缓存；Redis 不可用或内容损坏时返回 None（调用方降级为空结果，不抛到请求里）。"""
    try:
        raw = (client or _redis_client()).get(settings.DASHBOARD_LINK_CACHE_KEY)
    except redis.RedisError as exc:
        logger.warning("链路缓存读取失败: %s", exc)
        return None
    if raw is None:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        logger.warning("链路缓存内容不是合法 JSON")
        return None
    return payload if isinstance(payload, dict) else None


def _static_link_meta() -> dict[str, Any]:
    """展示字段随数据库配置走、不依赖 Zabbix：每次读库（链路采集目标表），改动即时生效。"""
    return load_links_config().meta()


def empty_link_payload() -> dict[str, Any]:
    """缓存未生成时的空壳：只带静态 meta，**不造任何数值点**。

    读接口用它保证前端永远拿得到 panels / scopes / targets，冷启动时能画出空图框；
    ``refreshed_at=None`` 表示「还没采到过」，前端据此提示数据未更新。
    """
    return {**_static_link_meta(), "points": [], "health": None, "refreshed_at": None}
