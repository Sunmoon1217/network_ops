# 2026-12 大屏供数与巡检模型迁入 ingest：上一迁移只认领了 state（表仍叫 analysis_*），
# 这里执行真实的 RENAME，把表名统一到 operator 前缀（Django 按 app label 的默认约定）。
# MySQL DDL 不可回滚，本迁移不可逆；执行前停止大屏/巡检 worker，避免重命名窗口期写入。

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('operator', '0007_collectionrun_inspectionconfig_inspectionrun_and_more'),
    ]

    operations = [
        migrations.AlterModelTable(name='collectionrun', table=None),
        migrations.AlterModelTable(name='dashboardmetric', table=None),
        migrations.AlterModelTable(name='inspectionconfig', table=None),
        migrations.AlterModelTable(name='inspectionmetricdaily', table=None),
        migrations.AlterModelTable(name='inspectionrun', table=None),
        migrations.AlterModelTable(name='inspectionsample', table=None),
        migrations.AlterModelTable(name='inspectiontarget', table=None),
        migrations.AlterModelTable(name='itsmcase', table=None),
        migrations.AlterModelTable(name='metricsample', table=None),
    ]
