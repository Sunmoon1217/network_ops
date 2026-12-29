"""删除 ``AccessFlow`` 的 11 列唯一约束：与 ``key_hash`` 唯一索引逻辑重复。

``key_hash`` 由 11 列确定性生成，唯一性已由它保证；11 列索引很宽，每条 ``INSERT IGNORE``
（含被忽略的）都要多检查一棵索引树。大表上 DROP INDEX 是在线 DDL，但会等元数据锁，
请在维护窗口执行。
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("analysis", "0017_accessflow_final"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="accessflow",
            name="uni_accessflow_action_key",
        ),
    ]
