"""访问流空流回收：删除已无命中且过了冷却期的 ``AccessFlow`` 行。

流表只增不删，``has_hit=False`` 且没有任何命中的旧流会永久留存；本模块按批用纯 SQL 清理
（先按索引取候选 id，再按主键批量 DELETE，DELETE 自身复核 ``has_hit`` 与 ``NOT EXISTS``），
批间短暂休眠。beat 周期条目 ``accessflow-prune`` 与 ``manage.py prune access-flows``
共用；设计见 handbook/analysis.md。
"""

from __future__ import annotations

import time
from datetime import timedelta
from logging import getLogger

from django.db import connection
from django.utils import timezone

from analysis.models import AccessFlow, AccessFlowHit

logger = getLogger(__name__)

#: 每批删除流数
_DEFAULT_BATCH_SIZE = 5000
#: 冷却期（天）：只删早于该天数创建的流，避开刚重建、has_hit 尚未刷新的流
_DEFAULT_GRACE_DAYS = 7
#: 单次运行最多批数（防失控，下一次周期继续）
_DEFAULT_MAX_BATCHES = 200
#: 批间休眠（秒），让 InnoDB purge 跟上
_DEFAULT_SLEEP_SECONDS = 0.2


def prune_orphan_flows(
    *,
    batch_size: int = _DEFAULT_BATCH_SIZE,
    grace_days: int = _DEFAULT_GRACE_DAYS,
    max_batches: int = _DEFAULT_MAX_BATCHES,
    sleep_seconds: float = _DEFAULT_SLEEP_SECONDS,
) -> int:
    """分批删除 ``has_hit=False``、超过 ``grace_days`` 天且无任何命中的流，返回删除行数。

    纯 SQL：SELECT 走 ``(has_hit, -created_at, -id)`` 索引取候选 id，再按主键批量 DELETE；
    DELETE 条件重复 ``has_hit=False`` 与 ``NOT EXISTS`` 命中，避免与并发重建误删（外键亦会拒绝）。
    每批一条 SQL、自动提交（autocommit），单批上限 ``batch_size``，最多 ``max_batches`` 批。
    """
    flow_table = AccessFlow._meta.db_table
    hit_table = AccessFlowHit._meta.db_table
    cutoff = timezone.now() - timedelta(days=grace_days)
    total = 0
    batches = 0
    started = time.perf_counter()
    with connection.cursor() as cursor:
        while batches < max_batches:
            cursor.execute(
                f"SELECT a.id FROM {flow_table} a "
                "WHERE a.has_hit = FALSE AND a.created_at < %s "
                f"AND NOT EXISTS (SELECT 1 FROM {hit_table} h WHERE h.flow_key = a.key_hash) "
                "LIMIT %s",
                [cutoff, batch_size],
            )
            ids = [row[0] for row in cursor.fetchall()]
            if not ids:
                break
            placeholders = ",".join(["%s"] * len(ids))
            cursor.execute(
                f"DELETE FROM {flow_table} WHERE id IN ({placeholders}) AND has_hit = FALSE AND NOT EXISTS (SELECT 1 FROM {hit_table} h WHERE h.flow_key = {flow_table}.key_hash)",
                ids,
            )
            deleted = cursor.rowcount or 0
            total += deleted
            batches += 1
            if not deleted:
                break
            if sleep_seconds:
                time.sleep(sleep_seconds)
    logger.debug(
        "[访问流计时] 空流回收 删除=%d 批=%d 冷却天数=%d 耗时=%dms",
        total,
        batches,
        grace_days,
        round((time.perf_counter() - started) * 1000),
    )
    return total
