# 2026-12 大屏供数与巡检模型迁入 ingest（operator）：本迁移只摘除本 app 的模型状态，
# **不动数据库表**——真实表由 operator 0008 重命名为 operator_* 前缀。历史数据不搬不删。
# 全部包在 SeparateDatabaseAndState 里（database_operations 为空）。

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('analysis', '0009_delete_linktarget'),
    ]

    state_operations = [
        migrations.DeleteModel(
            name='CollectionRun',
        ),
        migrations.DeleteModel(
            name='DashboardMetric',
        ),
        migrations.DeleteModel(
            name='InspectionConfig',
        ),
        migrations.RemoveField(
            model_name='inspectionmetricdaily',
            name='target',
        ),
        migrations.DeleteModel(
            name='InspectionRun',
        ),
        migrations.RemoveField(
            model_name='inspectionsample',
            name='target',
        ),
        migrations.DeleteModel(
            name='ItsmCase',
        ),
        migrations.DeleteModel(
            name='MetricSample',
        ),
        migrations.DeleteModel(
            name='RuntimeMonitor',
        ),
        migrations.DeleteModel(
            name='InspectionMetricDaily',
        ),
        migrations.DeleteModel(
            name='InspectionSample',
        ),
        migrations.DeleteModel(
            name='InspectionTarget',
        ),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(state_operations=state_operations),
    ]
