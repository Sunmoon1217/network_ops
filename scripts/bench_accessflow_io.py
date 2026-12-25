"""访问流写库 IO 基准（临时工具，不进业务链路）。

对比三种流键落库策略在 MySQL 上的往返次数、SQL 体积与耗时：
  A. 现状：11 列 OR 回查（直接调 analysis.policy_expand._fetch_flow_ids）
  B. 行值 IN 回查：``(11 列) IN ((...),...)`` 原生 SQL
  C. 哈希主键直写：规范键 blake2b 前 16 字节做主键，流与关系写入都不回查

用法（在主工作区执行，才能读到 envs/*.env；脚本内部把 worktree 根插进 sys.path）：
    .venv/bin/python .worktrees/accessflow-bulk-upsert/scripts/bench_accessflow_io.py --flows 100000 --policies 1000

在独立库 netops_bench_accessflow 建临时表，跑完自动删库，不碰业务库。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "netops.settings")
os.environ["DJANGO_ENV"] = "dev"

import django

django.setup()

from django.db import connection, models
from django.db.models import Q

from analysis.models import AccessFlow, AccessFlowHit, AccessFlowPolicy, flow_key_hash
from analysis.policy_expand import _KEY_FIELDS, _flow_from_key

BENCH_DB = "test_netops_bench_accessflow"
COLS = ",".join(_KEY_FIELDS)


class QueryStats:
    """统计一段代码里的 SQL 条数与近似体积（不缓存 SQL 文本，避免基准自身吃内存）。"""

    def __init__(self):
        self.count = 0
        self.bytes = 0

    def __call__(self, execute, sql, params, many, context):
        self.count += 1
        self.bytes += len(sql) + (len(str(params)) if params else 0)
        return execute(sql, params, many, context)


class BenchFlowHash(models.Model):
    key_hash = models.CharField(max_length=32, primary_key=True)
    key_text = models.CharField(max_length=255)

    class Meta:
        app_label = "analysis"
        db_table = "bench_flow_hash"


class BenchHitHash(models.Model):
    flow_hash = models.CharField(max_length=32)
    policy_id = models.BigIntegerField()

    class Meta:
        app_label = "analysis"
        db_table = "bench_hit_hash"
        constraints = (models.UniqueConstraint(fields=("flow_hash", "policy_id"), name="uni_bench_hit"),)


def ensure_database() -> None:
    """建一个空的基准库；账号需要 createdb 权限。"""
    import pymysql

    params = connection.settings_dict
    conn = pymysql.connect(host=params["HOST"], port=int(params["PORT"]), user=params["USER"], password=params["PASSWORD"], charset="utf8mb4")
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {BENCH_DB}")
        cur.execute(f"CREATE DATABASE {BENCH_DB} CHARACTER SET utf8mb4")
    conn.close()
    connection.close()
    connection.settings_dict["NAME"] = BENCH_DB
    connection.close()


def drop_database() -> None:
    import pymysql

    params = connection.settings_dict
    conn = pymysql.connect(host=params["HOST"], port=int(params["PORT"]), user=params["USER"], password=params["PASSWORD"], charset="utf8mb4")
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {BENCH_DB}")
    conn.close()


def create_tables() -> None:
    with connection.schema_editor() as editor:
        editor.create_model(AccessFlow)
        editor.create_model(AccessFlowPolicy)
        editor.create_model(AccessFlowHit)
        editor.create_model(BenchFlowHash)
        editor.create_model(BenchHitHash)


def make_keys(count: int) -> list[tuple]:
    """生成 count 条互不相同的流键（源地址逐条变化，保证唯一）。"""
    keys = []
    for index in range(count):
        keys.append(
            (
                f"10.{(index >> 16) & 255}.{(index >> 8) & 255}.{index & 255}",
                32,
                "",
                f"192.168.{(index >> 8) & 255}.{index & 255}",
                32,
                "",
                "tcp",
                str(1000 + index % 60000),
                "",
                "",
                "allow",
            )
        )
    return keys


def hash_of(key: tuple) -> str:
    return hashlib.blake2b("|".join(map(str, key)).encode(), digest_size=16).hexdigest()


def rowvalue_lookup(keys: list[tuple], batch: int) -> dict[tuple, int]:
    """行值 IN 版回查：一条 SQL 带 batch 个十一元组。"""
    mapping: dict[tuple, int] = {}
    with connection.cursor() as cursor:
        for start in range(0, len(keys), batch):
            chunk = keys[start : start + batch]
            placeholder = ",".join(["(" + ",".join(["%s"] * 11) + ")"] * len(chunk))
            sql = f"SELECT id,{COLS} FROM analysis_accessflow WHERE ({COLS}) IN ({placeholder})"
            params = [value for key in chunk for value in key]
            cursor.execute(sql, params)
            for row in cursor.fetchall():
                mapping[tuple(row[1:])] = int(row[0])
    return mapping


def timed(label: str, fn):
    stats = QueryStats()
    started = time.perf_counter()
    with connection.execute_wrapper(stats):
        result = fn()
    elapsed = (time.perf_counter() - started) * 1000
    print(f"{label:<36} {stats.count:>5} 条 SQL {stats.bytes / 1024:>10.1f} KB {elapsed:>10.1f} ms")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="访问流写库 IO 基准")
    parser.add_argument("--flows", type=int, default=100000, help="流条目数（默认 10 万）")
    parser.add_argument("--policies", type=int, default=1000, help="策略快照数（默认 1000）")
    parser.add_argument("--batch", type=int, default=500, help="回查/写入批大小（默认 500）")
    args = parser.parse_args()

    ensure_database()
    try:
        create_tables()
        print(f"\n== 配置：flows={args.flows} policies={args.policies} batch={args.batch} ==")

        # CPU 对照：生成键 + 序列化（展开/序列化侧的成本）
        started = time.perf_counter()
        keys = make_keys(args.flows)
        gen_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        payload = json.dumps([[list(key), [index % args.policies + 1]] for index, key in enumerate(keys)], separators=(",", ":"))
        json_ms = (time.perf_counter() - started) * 1000
        print(f"{'CPU 生成流键':<36} {'-':>5}      - {gen_ms:>10.1f} ms")
        print(f"{'CPU JSON 序列化':<36} {'-':>5}      - {json_ms:>10.1f} ms（{len(payload) / 1024 / 1024:.1f} MB）")

        # A. 现状：先查（空表）→ 插入 → 再查缺失
        print("\n-- A. 现状：11 列 OR 回查 + bulk_create --")
        timed("A1 回查（空表，插入前）", lambda: rowvalue_lookup(keys, args.batch))
        objects = [_flow_from_key(key) for key in keys]
        timed("A2 bulk_create 流", lambda: AccessFlow.objects.bulk_create(objects, batch_size=args.batch))
        flow_ids = timed("A3 回查缺失（插入后）", lambda: rowvalue_lookup(keys, args.batch))
        assert len(flow_ids) == args.flows

        # A4. 重放：全部键已存在时的回查（生产里最常见的路径）
        timed("A4 回查（全部命中，重放）", lambda: rowvalue_lookup(keys, args.batch))

        # B. 行值 IN
        print("\n-- B. 行值 IN 回查 --")
        mapped = timed("B1 行值 IN 回查（全部命中）", lambda: rowvalue_lookup(keys, args.batch))
        assert len(mapped) == args.flows

        # C. 哈希主键直写（流 + 关系，无回查）
        print("\n-- C. 哈希主键直写 --")
        hashes = [hash_of(key) for key in keys]
        flow_rows = [BenchFlowHash(key_hash=value, key_text="") for value in hashes]
        timed("C1 bulk_create 哈希流", lambda: BenchFlowHash.objects.bulk_create(flow_rows, batch_size=args.batch, ignore_conflicts=True))
        hit_rows = [BenchHitHash(flow_hash=value, policy_id=index % args.policies + 1) for index, value in enumerate(hashes)]
        timed("C2 bulk_create 哈希关系", lambda: BenchHitHash.objects.bulk_create(hit_rows, batch_size=args.batch, ignore_conflicts=True))

        # 策略快照：现状整设备全量查两次
        print("\n-- 策略快照 --")
        policy_rows = [AccessFlowPolicy(device_id=1, policy_pk=index + 1, context={"policy_pk": index + 1}) for index in range(args.policies)]
        AccessFlowPolicy.objects.bulk_create(policy_rows, batch_size=args.batch)
        pairs = [(1, index + 1) for index in range(args.policies)]
        timed("P1 旧：整设备全量查", lambda: list(AccessFlowPolicy.objects.filter(device_id__in=[1]).values_list("id", "device_id", "policy_pk", "context")))
        wanted = [pk for _device_id, pk in pairs]
        timed(
            "P2 新：只查本批身份",
            lambda: {row[1]: row for row in AccessFlowPolicy.objects.filter(device_id=1, policy_pk__in=wanted).values_list("id", "device_id", "policy_pk", "context")},
        )

        # 命中关系写入（现状需要 flow_id，映射已由 A3 拿到）
        print("\n-- 命中关系 --")
        policy_ids = {row.policy_pk: row.pk for row in AccessFlowPolicy.objects.filter(device_id=1)}
        hit_objects = [AccessFlowHit(flow_key_id=flow_key_hash(key), policy_id=policy_ids[index % args.policies + 1]) for index, key in enumerate(keys)]
        timed("H1 bulk_create 关系（现状，需 flow_id）", lambda: AccessFlowHit.objects.bulk_create(hit_objects, batch_size=args.batch))

        # sync_device 的全量 diff 读成本：逐 2000 行把该设备全部命中拉回内存
        def scan_hits() -> int:
            total, last_pk = 0, 0
            while True:
                rows = list(AccessFlowHit.objects.filter(policy__device_id=1, pk__gt=last_pk).order_by("pk").values_list("pk", "flow_key_id", "policy_id")[:2000])
                if not rows:
                    return total
                last_pk = int(rows[-1][0])
                total += len(rows)

        timed("H2 全设备命中分批拉回（2000/批）", scan_hits)

        # EXPLAIN：两种回查在满表上的执行计划
        print("\n-- EXPLAIN（500 键/条，满表）--")
        chunk = keys[: args.batch]
        or_query = Q()
        for key in chunk:
            or_query |= Q(**dict(zip(_KEY_FIELDS, key)))
        or_qs = AccessFlow.objects.filter(or_query).values_list("id", *_KEY_FIELDS)
        or_sql, or_params = or_qs.query.sql_with_params()
        placeholder = ",".join(["(" + ",".join(["%s"] * 11) + ")"] * len(chunk))
        in_sql = f"SELECT id,{COLS} FROM analysis_accessflow WHERE ({COLS}) IN ({placeholder})"
        in_params = [value for key in chunk for value in key]
        with connection.cursor() as cursor:
            for label, sql, params in (("11 列 OR", or_sql, or_params), ("行值 IN", in_sql, in_params)):
                print(f"{label}: {len(sql) / 1024:.1f} KB SQL")
                cursor.execute("EXPLAIN " + sql, params)
                for row in cursor.fetchall():
                    print("   ", row)
    finally:
        connection.close()
        drop_database()
        print("\n基准库已删除")


if __name__ == "__main__":
    main()
