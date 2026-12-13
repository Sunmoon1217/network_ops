"""seed_db_defaults：播种幂等（只建缺失行），已有行的值不被覆盖。"""

import pytest
from django.core.management import call_command

from core.models import IntegrationConfig, IntegrationCredential, RuntimeSetting
from ingest.models import InspectionConfig

RUNTIME_KEYS = {
    "ACCESS_FLOW_MAX_QUEUE",
    "ACCESS_FLOW_MAX_DELIVERIES",
    "DASHBOARD_LINK_WINDOW_HOURS",
    "DASHBOARD_LINK_CACHE_TTL",
}


@pytest.mark.django_db
def test_seed_creates_defaults():
    call_command("seed_db_defaults")
    assert set(RuntimeSetting.objects.values_list("key", flat=True)) == RUNTIME_KEYS
    assert RuntimeSetting.objects.get(key="ACCESS_FLOW_MAX_QUEUE").value == 500
    # 四套外部连接：zabbix / aliyun(prod+test) / autotask / dify
    assert IntegrationConfig.objects.count() == 5
    assert IntegrationConfig.objects.filter(system="aliyun").count() == 2
    dify = IntegrationConfig.objects.get(system="dify")
    assert dify.params["segment_max_tokens"] == 500
    assert dify.params["indexing_technique"] == "high_quality"
    # zabbix / dify 各带一条默认凭证（值留空，admin 填）
    assert IntegrationCredential.objects.filter(config__system="zabbix", is_default=True).exists()
    # 巡检配置单例
    assert InspectionConfig.objects.filter(pk=1).exists()


@pytest.mark.django_db
def test_seed_is_idempotent_and_never_overwrites():
    call_command("seed_db_defaults")
    RuntimeSetting.objects.filter(key="ACCESS_FLOW_MAX_QUEUE").update(value=999)
    call_command("seed_db_defaults")
    assert RuntimeSetting.objects.get(key="ACCESS_FLOW_MAX_QUEUE").value == 999
    assert IntegrationConfig.objects.count() == 5
