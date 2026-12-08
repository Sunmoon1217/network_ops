from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0014_alter_integrationconfig_instance_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="integrationconfig",
            name="instance",
            field=models.CharField(
                default="default",
                help_text="Zabbix / Autotask / Dify / 告警推送 / Grafana 固定 default；阿里云用 prod / test",
                max_length=32,
                verbose_name="实例",
            ),
        ),
        migrations.AlterField(
            model_name="integrationconfig",
            name="system",
            field=models.CharField(
                choices=[
                    ("zabbix", "Zabbix"),
                    ("aliyun", "阿里云"),
                    ("autotask", "Autotask"),
                    ("dify", "Dify"),
                    ("alarm_push", "告警推送"),
                    ("grafana", "Grafana"),
                ],
                max_length=32,
                verbose_name="外部系统",
            ),
        ),
    ]
