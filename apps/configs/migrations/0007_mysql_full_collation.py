"""MySQL 全库 collation 统一为 ``utf8mb4_0900_as_cs``（与 PostgreSQL 等值语义对齐）。

背景：MySQL 默认 ``utf8mb4_0900_ai_ci`` 不区分大小写与重音，唯一键会把
``Pool_Web`` / ``pool_web`` 判重；Python 侧 ``bulk_upsert`` 精确匹配、PostgreSQL
默认即区分——跨库语义不一致导致入库阶段整批撞唯一约束。本迁移把当前库**所有
基表** CONVERT 到 ``utf8mb4_0900_as_cs``（区分大小写与重音、NO PAD），并
``ALTER DATABASE`` 改库默认值，让之后新建的表（后续迁移 / 手动建表）也继承目标值。

为什么选 ``as_cs`` 而不是 ``utf8mb4_bin``：bin 是 PAD SPACE（尾随空格判等），
PG 的 varchar 没有这个语义；且 ``ai_ci -> as_cs`` 相等集合单调变小（纯放宽），
现有数据必然满足所有现有唯一索引，CONVERT 不可能撞 Duplicate entry，无需预检。

幂等：新部署的库由 compose 的 ``--collation-server`` pin 直接建在目标 collation
上，逐表跳过已一致的表、零开销；存量数据卷在本迁移一次性 CONVERT（重建索引、
锁表；MySQL DDL 隐式提交，失败恢复按 handbook/deploy.md「跨库差异」）。

state 侧**不动模型**：collation 不能写进 CharField（PG 上没有 utf8mb4_* collation，
字段定义带过去双后端迁移直接炸），与 assets.0029 同为按后端分建模式。
"""

from django.db import migrations

#: 全库统一的目标 collation：区分大小写/重音、NO PAD，与 PG varchar 等值语义一致
_TARGET_COLLATION = "utf8mb4_0900_as_cs"
#: 回滚目标 = MySQL 8 的 utf8mb4 默认 collation（compose pin 的旧值）
_DEFAULT_COLLATION = "utf8mb4_0900_ai_ci"


def _apply_collation(schema_editor, collation: str) -> None:
    """库默认值 + 所有基表统一到目标 collation；已一致的表跳过（幂等）。"""
    if schema_editor.connection.vendor != "mysql":
        return
    # 库默认值：后续迁移、手动建的新表从这里继承
    schema_editor.execute(f"ALTER DATABASE CHARACTER SET utf8mb4 COLLATE {collation}")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT TABLE_NAME, TABLE_COLLATION FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'"
        )
        tables = cursor.fetchall()
    for table, table_collation in tables:
        if table_collation == collation:
            continue
        schema_editor.execute(
            f"ALTER TABLE `{table}` CONVERT TO CHARACTER SET utf8mb4 COLLATE {collation}"
        )


def convert_to_target(apps, schema_editor):
    _apply_collation(schema_editor, _TARGET_COLLATION)


def convert_to_default(apps, schema_editor):
    _apply_collation(schema_editor, _DEFAULT_COLLATION)


class Migration(migrations.Migration):

    dependencies = [
        ("configs", "0006_deviceconfig_idx_devconf_dev_collected"),
    ]

    operations = [
        # atomic=False：MySQL 不能回滚 DDL，Django 禁止在事务里执行 ALTER DATABASE /
        # CONVERT（TransactionManagementError），同 assets.0029。逐表跳过已一致的
        # 表，失败重跑安全（跑过的表不再重复 CONVERT）。
        migrations.RunPython(convert_to_target, convert_to_default, atomic=False),
    ]
