"""seed：播种幂等（只建缺失行），已有 runtime 行的值不被覆盖。"""

import pytest
from django.core.management import call_command

from core.models import ConfigSetting, IntegrationConfig, IntegrationCredential
from ingest.models import InspectionConfig
from netops.config_schema import SETTINGS


@pytest.mark.django_db
def test_seed_creates_defaults():
    call_command("seed")
    assert set(ConfigSetting.objects.values_list("key", flat=True)) == set(SETTINGS)
    assert ConfigSetting.objects.get(key="ACCESS_FLOW_WRITE_THREADS").value == 4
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
    call_command("seed")
    ConfigSetting.objects.filter(key="ACCESS_FLOW_WRITE_THREADS").update(value=999)
    call_command("seed")
    assert ConfigSetting.objects.get(key="ACCESS_FLOW_WRITE_THREADS").value == 999
    assert IntegrationConfig.objects.count() == 5


@pytest.mark.django_db
def test_seed_dry_run_writes_nothing():
    call_command("seed", "--dry-run")
    assert not ConfigSetting.objects.exists()
    assert not IntegrationConfig.objects.exists()
    assert not InspectionConfig.objects.exists()
