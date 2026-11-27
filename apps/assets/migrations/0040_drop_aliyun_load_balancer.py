"""云 SLB 从 assets 迁出：实例搬进 configs，并给软资产补 cloud_instances。

AliyunLoadBalancer 是**可整表重建的外部事实缓存**，迁移前没有任何写入方
（采集与同步链路本次才落地），所以直接删表重建，不走 RENAME：存量库若有零星行，
下次 manage.py sync_aliyun_slb 会从云 API 全量重建。VPC / VSwitch 留在 assets。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("assets", "0039_aliyunloadbalancer_aliyunvpc_aliyunvswitch"),
    ]

    operations = [
        migrations.DeleteModel(
            name="AliyunLoadBalancer",
        ),
        migrations.AddField(
            model_name="loadbalancerservice",
            name="cloud_instances",
            field=models.JSONField(blank=True, default=list, verbose_name="云负载均衡实例"),
        ),
    ]
