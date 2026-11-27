"""云平台 SLB 配置行：实例 / 监听 / 服务器组（含主备）/ 后端服务器。

这四张表**不继承 ConfigBase**（云负载均衡没有 Device），purge_configs 不会清它们；
同步与字段映射见 handbook/assets.md「云平台 SLB」。实例表由 assets 0040 删除后用本迁移重建，
理由（缓存可整表重建、此前无写入方）写在那里。
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('configs', '0002_bulk_models'),
    ]

    operations = [
        migrations.CreateModel(
            name='AliyunLoadBalancer',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('load_balancer_id', models.CharField(max_length=64, unique=True, verbose_name='实例 ID')),
                ('load_balancer_name', models.CharField(blank=True, default='', max_length=128, verbose_name='名称')),
                ('load_balancer_status', models.CharField(blank=True, default='', max_length=32, verbose_name='实例状态')),
                ('business_status', models.CharField(blank=True, default='', max_length=32, verbose_name='业务状态')),
                ('spec_type', models.CharField(blank=True, default='', max_length=32, verbose_name='规格')),
                ('address_type', models.CharField(blank=True, default='', max_length=32, verbose_name='地址类型')),
                ('region_id', models.CharField(blank=True, default='', max_length=32, verbose_name='地域')),
                ('vpc_id', models.CharField(blank=True, default='', max_length=64, verbose_name='所属 VPC')),
                ('vswitch_id', models.CharField(blank=True, default='', max_length=64, verbose_name='所属交换机')),
                ('network_type', models.CharField(blank=True, default='', max_length=32, verbose_name='网络类型')),
                ('address', models.CharField(blank=True, default='', max_length=64, verbose_name='服务地址')),
                ('address_ip_version', models.CharField(blank=True, default='', max_length=32, verbose_name='IP 版本')),
                ('internet_charge_type', models.CharField(blank=True, default='', max_length=32, verbose_name='计费方式')),
                ('bandwidth', models.IntegerField(blank=True, null=True, verbose_name='带宽')),
                ('resource_group_id', models.CharField(blank=True, default='', max_length=64, verbose_name='资源组')),
                ('createtime', models.DateTimeField(blank=True, null=True, verbose_name='创建时间')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': '阿里云负载均衡',
                'verbose_name_plural': '阿里云负载均衡',
                'ordering': ('load_balancer_id',),
            },
        ),
        migrations.CreateModel(
            name='AliyunLbServerGroup',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('server_group_id', models.CharField(max_length=128, unique=True, verbose_name='服务器组 ID')),
                ('name', models.CharField(blank=True, default='', max_length=128, verbose_name='名称')),
                ('group_type', models.CharField(choices=[('vserver', '虚拟服务器组'), ('master_slave', '主备服务器组')], default='vserver', max_length=16, verbose_name='组类型')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('load_balancer', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='server_groups', to='configs.aliyunloadbalancer', verbose_name='所属实例')),
            ],
            options={
                'verbose_name': '阿里云 SLB 服务器组',
                'verbose_name_plural': '阿里云 SLB 服务器组',
                'ordering': ('load_balancer', 'name', 'server_group_id'),
            },
        ),
        migrations.CreateModel(
            name='AliyunLbBackendServer',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('server_id', models.CharField(max_length=128, verbose_name='后端 ID')),
                ('address', models.CharField(blank=True, default='', max_length=64, verbose_name='后端地址')),
                ('port', models.CharField(blank=True, default='', max_length=15, verbose_name='后端端口')),
                ('weight', models.IntegerField(blank=True, null=True, verbose_name='权重')),
                ('server_type', models.CharField(blank=True, default='', max_length=16, verbose_name='后端类型')),
                ('is_backup', models.BooleanField(default=False, verbose_name='是否备机')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('server_group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='backends', to='configs.aliyunlbservergroup', verbose_name='所属服务器组')),
            ],
            options={
                'verbose_name': '阿里云 SLB 后端服务器',
                'verbose_name_plural': '阿里云 SLB 后端服务器',
                'ordering': ('server_group', 'server_id', 'port'),
                'constraints': [models.UniqueConstraint(fields=('server_group', 'server_id', 'port'), name='uni_aliyun_lb_backend_group_server_port')],
            },
        ),
        migrations.CreateModel(
            name='AliyunLbListener',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('port', models.CharField(max_length=15, verbose_name='前端端口')),
                ('protocol', models.CharField(max_length=16, verbose_name='协议')),
                ('status', models.CharField(blank=True, default='', max_length=20, verbose_name='状态')),
                ('backend_port', models.CharField(blank=True, default='', max_length=15, verbose_name='后端端口')),
                ('scheduler', models.CharField(blank=True, default='', max_length=32, verbose_name='调度算法')),
                ('health_check', models.JSONField(blank=True, default=dict, verbose_name='健康检查')),
                ('certificate_id', models.CharField(blank=True, default='', max_length=128, verbose_name='证书 ID')),
                ('server_group_id', models.CharField(blank=True, default='', max_length=128, verbose_name='关联服务器组 ID')),
                ('server_group_name', models.CharField(blank=True, default='', max_length=128, verbose_name='关联服务器组')),
                ('description', models.CharField(blank=True, default='', max_length=255, verbose_name='描述')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('load_balancer', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='listeners', to='configs.aliyunloadbalancer', verbose_name='所属实例')),
            ],
            options={
                'verbose_name': '阿里云 SLB 监听',
                'verbose_name_plural': '阿里云 SLB 监听',
                'ordering': ('load_balancer', 'port', 'protocol'),
                'constraints': [models.UniqueConstraint(fields=('load_balancer', 'port', 'protocol'), name='uni_aliyun_lb_listener_port_proto')],
            },
        ),
    ]
