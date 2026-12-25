import ipaddress

from django.db import migrations, models


def _canon_ip(value):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


def migrate_address_book(apps, schema_editor):
    """旧数据归一：host 单 IP → subnet /32|/128；subnet 合成 ip_start/ip_end；ip_netmask 转文本。"""
    AddressBook = apps.get_model("configs", "AddressBook")
    for book in AddressBook.objects.all().iterator():
        netmask = "" if book.ip_netmask is None else str(book.ip_netmask).strip()
        changes = {}
        if book.address_type == "subnet":
            ip = _canon_ip(book.ip_address)
            if ip:
                if netmask:
                    try:
                        network = ipaddress.ip_network(f"{ip}/{netmask}", strict=False)
                        changes["ip_start"] = str(network.network_address)
                        changes["ip_end"] = str(network.broadcast_address)
                        changes["ip_netmask"] = str(network.prefixlen)
                    except ValueError:
                        pass
                if "ip_start" not in changes:
                    version = ipaddress.ip_address(ip).version
                    changes["ip_start"] = ip
                    changes["ip_end"] = ip
                    changes["ip_netmask"] = "32" if version == 4 else "128"
            else:
                changes["ip_netmask"] = netmask
        elif book.address_type == "host":
            ip = _canon_ip(book.ip_address)
            if ip:
                version = ipaddress.ip_address(ip).version
                changes.update(
                    {
                        "address_type": "subnet",
                        "ip_start": ip,
                        "ip_end": ip,
                        "ip_netmask": "32" if version == 4 else "128",
                    }
                )
            else:
                changes["ip_netmask"] = netmask
        else:
            changes["ip_netmask"] = netmask

        if changes:
            for field, value in changes.items():
                setattr(book, field, value)
            book.save(update_fields=list(changes))


class Migration(migrations.Migration):
    dependencies = [
        ("configs", "0013_configsignature"),
    ]

    operations = [
        migrations.AddField(
            model_name="addressbook",
            name="host",
            field=models.CharField(blank=True, default="", max_length=255, verbose_name="域名"),
        ),
        migrations.AlterField(
            model_name="addressbook",
            name="ip_netmask",
            field=models.CharField(blank=True, default="", max_length=10, null=True, verbose_name="前缀长度"),
        ),
        migrations.RunPython(migrate_address_book, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="addressbook",
            name="ip_netmask",
            field=models.CharField(blank=True, default="", max_length=10, verbose_name="前缀长度"),
        ),
        migrations.AlterField(
            model_name="addressbook",
            name="address_type",
            field=models.CharField(choices=[("host", "域名"), ("subnet", "子网"), ("range", "地址范围"), ("addressbook", "地址簿")], max_length=20, verbose_name="地址类型"),
        ),
        migrations.RemoveField(
            model_name="addressbook",
            name="ip_address",
        ),
    ]
