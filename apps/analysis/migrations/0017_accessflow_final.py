"""访问流最终态（分支压缩迁移：合并 key_hash 身份、has_hit、目的域名、覆盖索引与回填）。

历史数据回填：``AccessFlow.key_hash`` 按冻结算法 blake2b-128 计算；``AccessFlowHit.flow_key``
由旧 ``flow_id`` 关联 ``AccessFlow.key_hash`` 写入；``has_hit`` 按现有命中回填；
命中表按 ``(flow_key, policy)`` 去重后建唯一约束。大表的回填与加索引请在维护窗口执行。
"""

import hashlib
import json

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Count

KEY_FIELDS = (
    "src_ip",
    "src_prefix",
    "src_range_end",
    "dst_ip",
    "dst_prefix",
    "dst_range_end",
    "protocol",
    "port",
    "port2",
    "service_name",
    "action",
)


def _flow_key_hash(values) -> str:
    payload = json.dumps(list(values), separators=(",", ":"), ensure_ascii=False)
    return hashlib.blake2b(payload.encode(), digest_size=16).hexdigest()


def fill_flow_key_hash(apps, schema_editor):
    AccessFlow = apps.get_model("analysis", "AccessFlow")
    db = schema_editor.connection.alias
    batch = []
    queryset = AccessFlow.objects.using(db).only("pk", *KEY_FIELDS).order_by("pk").iterator(chunk_size=2000)
    for row in queryset:
        row.key_hash = _flow_key_hash(getattr(row, name) for name in KEY_FIELDS)
        batch.append(row)
        if len(batch) >= 1000:
            AccessFlow.objects.using(db).bulk_update(batch, ["key_hash"], batch_size=1000)
            batch.clear()
    if batch:
        AccessFlow.objects.using(db).bulk_update(batch, ["key_hash"], batch_size=1000)


def fill_hit_flow_key(apps, schema_editor):
    AccessFlow = apps.get_model("analysis", "AccessFlow")
    AccessFlowHit = apps.get_model("analysis", "AccessFlowHit")
    conn = schema_editor.connection
    quote = conn.ops.quote_name
    flow_table = quote(AccessFlow._meta.db_table)
    hit_table = quote(AccessFlowHit._meta.db_table)
    id_col = quote("id")
    key_col = quote("key_hash")
    old_col = quote(AccessFlowHit._meta.get_field("flow").column)
    new_col = quote("flow_key")
    if conn.vendor == "mysql":
        sql = f"UPDATE {hit_table} h JOIN {flow_table} f ON h.{old_col} = f.{id_col} SET h.{new_col} = f.{key_col} WHERE h.{new_col} IS NULL"
    elif conn.vendor == "postgresql":
        sql = f"UPDATE {hit_table} h SET {new_col} = f.{key_col} FROM {flow_table} f WHERE f.{id_col} = h.{old_col} AND h.{new_col} IS NULL"
    else:
        sql = f"UPDATE {hit_table} SET {new_col} = (SELECT f.{key_col} FROM {flow_table} f WHERE f.{id_col} = {hit_table}.{old_col}) WHERE {new_col} IS NULL"
    with conn.cursor() as cursor:
        cursor.execute(sql)


def dedupe_hits(apps, schema_editor):
    """同 ``(flow_key, policy)`` 只保留 id 最大的一条（防御历史重复），为唯一定位键铺路。"""
    hit_model = apps.get_model("analysis", "AccessFlowHit")
    duplicates = hit_model.objects.values("flow_key_id", "policy_id").annotate(total=Count("id")).filter(total__gt=1)
    for row in duplicates:
        same_key = hit_model.objects.filter(flow_key_id=row["flow_key_id"], policy_id=row["policy_id"])
        keep = same_key.order_by("-id").values_list("id", flat=True).first()
        same_key.exclude(id=keep).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("analysis", "0016_accessflowhit_accessflowpolicy_and_more"),
        # 先让全库 collation 统一到 utf8mb4_0900_as_cs，再建 key_hash↔flow_key 的 varchar 外键
        ("configs", "0007_mysql_full_collation"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="accessflow",
            options={"ordering": ("-created_at", "-pk"), "verbose_name": "访问流", "verbose_name_plural": "访问流"},
        ),
        migrations.AddField(
            model_name="accessflow",
            name="key_hash",
            field=models.CharField(editable=False, max_length=32, null=True, verbose_name="流键哈希"),
        ),
        migrations.RunPython(fill_flow_key_hash, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="accessflow",
            name="key_hash",
            field=models.CharField(editable=False, max_length=32, unique=True, verbose_name="流键哈希"),
        ),
        migrations.AddField(
            model_name="accessflowhit",
            name="flow_key",
            field=models.ForeignKey(
                db_column="flow_key",
                db_index=False,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="hits",
                to="analysis.accessflow",
                to_field="key_hash",
                verbose_name="访问流键",
            ),
        ),
        migrations.RunPython(fill_hit_flow_key, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="accessflowhit",
            name="flow_key",
            field=models.ForeignKey(
                db_column="flow_key",
                db_index=False,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="hits",
                to="analysis.accessflow",
                to_field="key_hash",
                verbose_name="访问流键",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="accessflowhit",
            name="uni_accessflow_hit",
        ),
        migrations.RemoveField(
            model_name="accessflowhit",
            name="flow",
        ),
        migrations.AddField(
            model_name="accessflowpolicy",
            name="signature",
            field=models.CharField(blank=True, default="", max_length=32, verbose_name="已应用策略签名"),
        ),
        migrations.AddField(
            model_name="accessflow",
            name="has_hit",
            field=models.BooleanField(default=False, verbose_name="有命中"),
        ),
        migrations.RunSQL(
            sql="UPDATE analysis_accessflow SET has_hit = TRUE WHERE key_hash IN (SELECT flow_key FROM analysis_accessflowhit)",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AlterField(
            model_name="accessflow",
            name="dst_ip",
            field=models.CharField(max_length=255, verbose_name="目的地址"),
        ),
        migrations.RunPython(dedupe_hits, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="accessflowhit",
            constraint=models.UniqueConstraint(fields=("flow_key", "policy"), name="uni_accessflow_hit"),
        ),
        migrations.AlterField(
            model_name="accessflowhit",
            name="policy",
            field=models.ForeignKey(
                db_index=False,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="flow_hits",
                to="analysis.accessflowpolicy",
                verbose_name="策略上下文",
            ),
        ),
        migrations.AddIndex(
            model_name="accessflowhit",
            index=models.Index(fields=["policy", "flow_key"], name="idx_af_hit_policy_flow"),
        ),
        migrations.AddIndex(
            model_name="accessflow",
            index=models.Index(fields=["has_hit", "-created_at", "-id"], name="idx_af_has_hit_order"),
        ),
    ]
