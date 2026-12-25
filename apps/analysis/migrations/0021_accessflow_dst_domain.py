from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("analysis", "0020_accessflow_has_hit"),
    ]

    operations = [
        migrations.AlterField(
            model_name="accessflow",
            name="dst_ip",
            field=models.CharField(max_length=255, verbose_name="目的地址"),
        ),
    ]
