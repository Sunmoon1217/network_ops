"""配置键改名：ACCESS_FLOW_WRITE_BATCH → ACCESS_FLOW_SHARD_SIZE（默认 1000 升 5000）。

旧行存在时：保留自定义值；来源 default 且值仍是旧默认 1000 的升为 5000；目标键已存在
则只删旧行。分支上原来的 0019（改默认值）与 0020（改名）合并为这一个迁移。
"""

from django.db import migrations


def rename_setting(apps, schema_editor):
    ConfigSetting = apps.get_model("core", "ConfigSetting")
    old = ConfigSetting.objects.filter(key="ACCESS_FLOW_WRITE_BATCH").first()
    if old is None:
        return
    if ConfigSetting.objects.filter(key="ACCESS_FLOW_SHARD_SIZE").exists():
        old.delete()
        return
    old.key = "ACCESS_FLOW_SHARD_SIZE"
    old.default_value = 5000
    if old.source == "default" and old.value == 1000:
        old.value = 5000
    old.save(update_fields=["key", "default_value", "value"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0018_configsetting_delete_runtimesetting"),
    ]

    operations = [
        migrations.RunPython(rename_setting, migrations.RunPython.noop),
    ]
