from django.db import migrations


def rename_setting(apps, schema_editor):
    """旧 ACCESS_FLOW_WRITE_BATCH 语义换成 ACCESS_FLOW_SHARD_SIZE；保留自定义值，旧默认 1000 升 5000。"""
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
        ("core", "0019_update_access_flow_shard_default"),
    ]

    operations = [
        migrations.RunPython(rename_setting, migrations.RunPython.noop),
    ]
