"""环境判定规则：设备按安全区（测试区之外都是生产）、云账号按资源集。"""

import pytest

from assets.services.environment import environment_for_resource_set, environment_for_security_zone


@pytest.mark.django_db
def test_security_zone_environment():
    assert environment_for_security_zone("测试区") == "test"
    assert environment_for_security_zone("核心区") == "prod"
    assert environment_for_security_zone("") == "prod"
    assert environment_for_security_zone(None) == "prod"


def test_resource_set_environment():
    assert environment_for_resource_set("测试资源集") == "test"
    assert environment_for_resource_set("test") == "test"
    assert environment_for_resource_set("生产") == "prod"
    assert environment_for_resource_set("") == "prod"
