from django.db import migrations


def update_shard_default(apps, schema_editor):
    """旧默认值 1000 的分片大小升级为 5000（只改来源为 default 且未改过值的行）。"""
    ConfigSetting = apps.get_model("core", "ConfigSetting")
    for row in ConfigSetting.objects.filter(key="ACCESS_FLOW_WRITE_BATCH", source="default"):
        if row.value == 1000:
            row.value = 5000
            row.default_value = 5000
            row.save(update_fields=["value", "default_value"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0018_configsetting_delete_runtimesetting"),
    ]

    operations = [
        migrations.RunPython(update_shard_default, migrations.RunPython.noop),
    ]
