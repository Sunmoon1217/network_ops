"""把「回收进数据库的环境变量」的默认值播种成可编辑的 DB 行（幂等：只建缺失行，不动已有值）。

回收清单（哪些环境变量改由数据库提供，详见 handbook/settings.md「运行时参数」与「外部连接配置」）：

- ``core.RuntimeSetting``（后台「运行时参数」，原同名环境变量）：
  ``ACCESS_FLOW_MAX_QUEUE`` / ``ACCESS_FLOW_MAX_DELIVERIES`` /
  ``DASHBOARD_LINK_WINDOW_HOURS`` / ``DASHBOARD_LINK_CACHE_TTL``
- ``core.IntegrationConfig`` + 默认凭证（后台「外部连接配置」，原 settings 四套 env 配置）：
  - ``ZABBIX_URL`` / ``ZABBIX_TOKEN`` / ``ZABBIX_USER`` / ``ZABBIX_PASSWORD`` / ``ZABBIX_TIMEOUT``
    → ``zabbix/default``
  - ``ALIYUN_REGION`` / ``ALIYUN_ECS|VPC|SLB|SLS|ASAPI_ENDPOINT`` /
    ``ALIYUN_PROD_ACCESS_KEY_ID|SECRET`` → ``aliyun/prod``
  - ``ALIYUN_TEST_ACCESS_KEY_ID|SECRET`` → ``aliyun/test``
  - ``AUTOTASK_BASE_URL`` / ``AUTOTASK_TIMEOUT`` → ``autotask/default``
  - ``DIFY_API_BASE_URL`` / ``DIFY_API_KEY`` / ``DIFY_DATASET_ID`` / ``DIFY_INDEXING_TECHNIQUE`` /
    ``DIFY_TIMEOUT`` / ``DIFY_PROCESS_MODE`` / ``DIFY_SEGMENT_SEPARATOR`` /
    ``DIFY_SEGMENT_MAX_TOKENS`` → ``dify/default``（扩展参数在 ``params``）
- ``operator.InspectionConfig``（后台「巡检配置」单例，原 ``INSPECTION_RETENTION_DAYS``）：
  ``load()`` 本就懒自建，这里确保默认行存在。

播种的是**旧代码默认值**，且未建行 / 空值时消费方一律回落默认或判未启用——播种只影响
admin 可见性，不改变运行行为；已有行（含值）一律不动。真实地址 / 凭据仍需在 admin 填。
"""

from django.apps import apps
from django.core.management.base import BaseCommand

from core.models import IntegrationCredential
from core.runtime import SETTING_DEFAULTS

#: 外部连接的 (system, instance) 播种清单：库名/账号以外的字段全部取旧代码默认值（空 = 未配置）
_INTEGRATION_SEEDS = [
    # (system, instance, 凭证名)。zabbix / dify / aliyun 各带一条默认凭证（值留空，admin 填）；
    # autotask 无凭据（内网服务免认证）
    ("zabbix", "default", "默认凭证"),
    ("aliyun", "prod", "生产账号"),
    ("aliyun", "test", "测试账号"),
    ("autotask", "default", ""),
    ("dify", "default", "默认凭证"),
]

#: dify 实例的扩展参数默认值（原 DIFY_* 环境变量的非凭据项）
_DIFY_PARAMS = {
    "dataset_id": "",
    "indexing_technique": "high_quality",
    "process_mode": "automatic",
    "segment_separator": "\n",
    "segment_max_tokens": 500,
}


class Command(BaseCommand):
    help = "播种回收进数据库的环境变量默认值（运行时参数 / 外部连接 / 巡检配置；幂等，只建缺失行）"

    def handle(self, *args, **options):
        created = []

        # 1) 运行时参数：原 ACCESS_FLOW_* / DASHBOARD_LINK_* 同名环境变量
        for key, value in SETTING_DEFAULTS.items():
            _, was_created = self._runtime_model().objects.get_or_create(key=key, defaults={"value": value})
            if was_created:
                created.append(f"RuntimeSetting:{key}={value}")

        # 2) 外部连接配置 + 默认凭证（值留空，admin 填真实地址与凭据）
        for system, instance, cred_name in _INTEGRATION_SEEDS:
            row, was_created = self._config_model().objects.get_or_create(
                system=system,
                instance=instance,
                defaults={"timeout": 30, "params": _DIFY_PARAMS if system == "dify" else {}},
            )
            if was_created:
                created.append(f"IntegrationConfig:{system}/{instance}")
            if cred_name:
                _, was_created = IntegrationCredential.objects.get_or_create(
                    config=row,
                    name=cred_name,
                    defaults={"auth_type": "none", "is_default": True},
                )
                if was_created:
                    created.append(f"IntegrationCredential:{system}/{instance}/{cred_name}")

        # 3) 巡检配置单例（原 INSPECTION_RETENTION_DAYS 等；load() 本就懒自建，这里确保行存在）。
        #    经 app registry 取模型，避免 core → ingest 的模块级依赖。
        _, was_created = apps.get_model("operator", "InspectionConfig").objects.get_or_create(pk=1)
        if was_created:
            created.append("InspectionConfig:pk=1")

        if created:
            self.stdout.write(f"已创建 {len(created)} 行默认值：")
            for item in created:
                self.stdout.write(f"  - {item}")
        else:
            self.stdout.write("全部默认行已存在，未做改动")

    @staticmethod
    def _runtime_model():
        from core.models import RuntimeSetting

        return RuntimeSetting

    @staticmethod
    def _config_model():
        from core.models import IntegrationConfig

        return IntegrationConfig
