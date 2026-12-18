# 巡检重构：统一目标表 + 历史明细表 + 日统计表；旧的两类目标表与两张日聚合表删除（历史数据不迁移，可重采集）

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('analysis', '0005_inspection_schedule_config'),
    ]

    operations = [
        migrations.DeleteModel(
            name='InspectionDeviceTarget',
        ),
        migrations.DeleteModel(
            name='DeviceMetricDaily',
        ),
        migrations.DeleteModel(
            name='InterfaceMetricDaily',
        ),
        migrations.DeleteModel(
            name='InspectionTarget',
        ),
        migrations.CreateModel(
            name='InspectionTarget',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('topic', models.CharField(max_length=128, verbose_name='巡检主题')),
                ('host_param', models.CharField(max_length=128, verbose_name='主机参数')),
                ('hostid', models.CharField(blank=True, default='', max_length=64, verbose_name='主机ID缓存')),
                ('item_param', models.CharField(blank=True, default='', max_length=256, verbose_name='监控项参数')),
                ('itemids', models.JSONField(blank=True, default=list, verbose_name='监控项ID缓存')),
                ('enabled', models.BooleanField(default=True, verbose_name='启用')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新时间')),
            ],
            options={
                'verbose_name': '巡检目标',
                'verbose_name_plural': '巡检目标',
                'ordering': ('topic', 'host_param', 'item_param'),
            },
        ),
        migrations.AddConstraint(
            model_name='inspectiontarget',
            constraint=models.UniqueConstraint(fields=('topic', 'host_param', 'item_param'), name='uni_inspection_target'),
        ),
        migrations.CreateModel(
            name='InspectionSample',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('date', models.DateField(verbose_name='业务日期')),
                ('itemid', models.CharField(max_length=64, verbose_name='监控项ID')),
                ('clock', models.BigIntegerField(verbose_name='采样时刻(unix秒)')),
                ('value', models.FloatField(verbose_name='样本值')),
                ('target', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='samples', to='analysis.inspectiontarget', verbose_name='巡检目标')),
            ],
            options={
                'verbose_name': '巡检历史明细',
                'verbose_name_plural': '巡检历史明细',
                'ordering': ('-date', 'target_id', 'itemid', 'clock'),
            },
        ),
        migrations.AddConstraint(
            model_name='inspectionsample',
            constraint=models.UniqueConstraint(fields=('target', 'itemid', 'clock'), name='uni_inspection_sample'),
        ),
        migrations.AddIndex(
            model_name='inspectionsample',
            index=models.Index(fields=['date'], name='idx_inspection_sample_date'),
        ),
        migrations.CreateModel(
            name='InspectionMetricDaily',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('date', models.DateField(verbose_name='业务日期')),
                ('host', models.CharField(blank=True, default='', max_length=128, verbose_name='主机名')),
                ('avg', models.FloatField(null=True, verbose_name='日均')),
                ('max', models.FloatField(null=True, verbose_name='峰值')),
                ('min', models.FloatField(null=True, verbose_name='最低')),
                ('samples', models.PositiveIntegerField(default=0, verbose_name='样本数')),
                ('target', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='metrics', to='analysis.inspectiontarget', verbose_name='巡检目标')),
            ],
            options={
                'verbose_name': '巡检日统计',
                'verbose_name_plural': '巡检日统计',
                'ordering': ('-date', 'target_id'),
            },
        ),
        migrations.AddConstraint(
            model_name='inspectionmetricdaily',
            constraint=models.UniqueConstraint(fields=('target', 'date'), name='uni_inspection_metric_day'),
        ),
        migrations.AddIndex(
            model_name='inspectionmetricdaily',
            index=models.Index(fields=['date'], name='idx_inspection_metric_date'),
        ),
        migrations.RemoveField(
            model_name='inspectionrun',
            name='device_count',
        ),
        migrations.RemoveField(
            model_name='inspectionrun',
            name='interface_count',
        ),
        migrations.AddField(
            model_name='inspectionrun',
            name='target_count',
            field=models.PositiveIntegerField(default=0, verbose_name='目标条数'),
        ),
        migrations.AddField(
            model_name='inspectionrun',
            name='sample_count',
            field=models.PositiveIntegerField(default=0, verbose_name='样本条数'),
        ),
    ]
