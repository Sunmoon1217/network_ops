"""负载均衡资产把成员数换成成员列表：成员 IP 也是资产信息。

旧的 ``member_count`` 只记个数、成员还得回配置行反查；改成 ``members``
（``地址#端口`` 列表，与 ``DomainAsset.vips`` 同口径）后资产本身即可按成员 IP
查归属。存量行 ``members`` 为空，由下次 ``sync_soft_assets`` 重建补全。
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("assets", "0049_alter_domainasset_options"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="loadbalancerservice",
            name="member_count",
        ),
        migrations.AddField(
            model_name="loadbalancerservice",
            name="members",
            field=models.JSONField(blank=True, default=list, verbose_name="成员列表"),
        ),
    ]
