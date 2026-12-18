"""移除 ``AliyunProfile`` 的 ``tls_cipher`` 类型（阿里云 TLS 加密策略不再采集）。

``ListTLSCipherPolicies`` 在现场环境不可用，采集侧已删掉这一路；``tls_cipher`` 行属于
账号级清单，只按 ``profile_id`` upsert、也不随 ``--prune`` 清理，留着就是永不刷新的旧数据，
所以随本迁移一次性删除。监听上的策略 ID 不受影响（来自监听属性接口，
见 handbook/assets.md「云平台 SLB」）。
"""

from django.db import migrations, models


def delete_tls_cipher_profiles(apps, schema_editor):
    """删除存量 TLS 加密策略行；反向不恢复（数据无法重建）。"""
    AliyunProfile = apps.get_model("configs", "AliyunProfile")
    AliyunProfile.objects.filter(profile_type="tls_cipher").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("configs", "0007_mysql_full_collation"),
    ]

    operations = [
        # 先删数据再收选项：choices 是 Django 层约束，顺序不影响建表语句
        migrations.RunPython(delete_tls_cipher_profiles, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="aliyunprofile",
            name="profile_type",
            field=models.CharField(choices=[("acl", "访问控制列表"), ("server_certificate", "服务器证书")], max_length=20, verbose_name="类型"),
        ),
    ]
