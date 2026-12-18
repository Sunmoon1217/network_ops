"""告警只读查询：列表不带 payload、详情带原始报文、过滤与排序参数、全局统计、写方法拒绝。"""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from analysis.models import Alarm

LIST_URL = "/api/analysis/alarms/"
SUMMARY_URL = "/api/analysis/alarms/summary/"


def _alarm(received_at, **fields):
    """建一条告警并把接收时间改写成 ``received_at``（``auto_now_add`` 不认 create 传入的值）。"""
    alarm = Alarm.objects.create(**fields)
    Alarm.objects.filter(pk=alarm.pk).update(received_at=received_at)
    alarm.refresh_from_db()
    return alarm


@pytest.fixture
def seeded():
    """两条昨日（SLS P2、SLS 未分级）+ 两条今日（SLS P2、云监控 Critical），接收时间依次递增。"""
    now = timezone.localtime()
    yesterday = now - timedelta(days=1)
    return [
        _alarm(yesterday, source="sls", subject="连接数过高", severity="P2", target="10.0.0.2", payload={"k": "old-sls"}),
        _alarm(yesterday + timedelta(seconds=1), source="sls", subject="证书即将过期", severity="", target="10.0.0.3", payload={"k": "unranked"}),
        _alarm(now, source="sls", subject="日志错误率告警", severity="P2", target="10.0.0.1", payload={"k": "today-sls"}),
        _alarm(now + timedelta(seconds=1), source="cloudmonitor", subject="SLB 后端异常", severity="Critical", target="lb-bp1", payload={"k": "today-cm"}),
    ]


@pytest.mark.django_db
def test_read_requires_authentication(normal_user):
    """走全局权限：匿名 401，普通用户可读。"""
    assert APIClient().get(LIST_URL).status_code == 401
    assert APIClient().get(SUMMARY_URL).status_code == 401

    client = APIClient()
    client.force_authenticate(user=normal_user)
    assert client.get(LIST_URL).status_code == 200
    assert client.get(SUMMARY_URL).status_code == 200


@pytest.mark.django_db
def test_list_hides_payload_and_orders_newest_first(api_client, seeded):
    """列表行不带 payload、带 source_display；默认按接收时间倒序。"""
    data = api_client.get(LIST_URL).json()

    assert data["count"] == 4
    assert [row["subject"] for row in data["results"]] == ["SLB 后端异常", "日志错误率告警", "证书即将过期", "连接数过高"]
    assert "payload" not in data["results"][0]
    assert data["results"][0]["source_display"] == "云监控告警（SLB 等）"


@pytest.mark.django_db
def test_detail_includes_payload(api_client, seeded):
    """详情在列表字段之上带原始报文；不存在返回 404。"""
    data = api_client.get(f"{LIST_URL}{seeded[0].pk}/").json()

    assert data["subject"] == "连接数过高"
    assert data["payload"] == {"k": "old-sls"}
    assert api_client.get(f"{LIST_URL}999999/").status_code == 404


@pytest.mark.django_db
def test_filters_and_search(api_client, seeded):
    """source / severity 精确匹配，start / end 是接收时间闭区间，search 模糊匹配。"""

    def subjects(**params):
        return sorted(row["subject"] for row in api_client.get(LIST_URL, params).json()["results"])

    assert subjects(source="cloudmonitor") == ["SLB 后端异常"]
    assert subjects(source="sls", severity="P2") == sorted(["日志错误率告警", "连接数过高"])
    # 以今日第一条的接收时间为界：闭区间两端都算命中
    boundary = seeded[2].received_at.isoformat()
    assert subjects(start=boundary) == sorted(["日志错误率告警", "SLB 后端异常"])
    assert subjects(end=boundary) == sorted(["日志错误率告警", "连接数过高", "证书即将过期"])
    assert subjects(search="10.0.0") == sorted(["日志错误率告警", "连接数过高", "证书即将过期"])


@pytest.mark.django_db
def test_invalid_filter_params_are_rejected(api_client):
    """未知来源、非法时间一律 400，不静默当成不过滤。"""
    assert api_client.get(LIST_URL, {"source": "zabbix"}).status_code == 400
    assert api_client.get(LIST_URL, {"start": "yesterday"}).status_code == 400
    assert "end" in api_client.get(LIST_URL, {"end": "2026-13-40"}).json()


@pytest.mark.django_db
def test_ordering_param(api_client, seeded):
    """ordering=received_at 正序时最早的在前。"""
    data = api_client.get(LIST_URL, {"ordering": "received_at"}).json()

    assert [row["subject"] for row in data["results"]] == ["连接数过高", "证书即将过期", "日志错误率告警", "SLB 后端异常"]


@pytest.mark.django_db
def test_write_methods_not_allowed(operator_client, seeded):
    """只读 ViewSet：操作员的增删改也是 405，数据不变。"""
    detail = f"{LIST_URL}{seeded[0].pk}/"

    assert operator_client.post(LIST_URL, {"subject": "x"}, format="json").status_code == 405
    assert operator_client.patch(detail, {"subject": "x"}, format="json").status_code == 405
    assert operator_client.delete(detail).status_code == 405
    assert Alarm.objects.count() == 4


@pytest.mark.django_db
def test_summary_counts(api_client, seeded):
    """总数 / 今日 / 按来源（没数据的来源也列出、计 0）/ 按级别（空级别记「未分级」，按数量降序）。"""
    data = api_client.get(SUMMARY_URL).json()

    assert (data["total"], data["today"]) == (4, 2)
    assert data["by_source"] == [
        {"value": "sls", "label": "SLS 告警", "count": 3},
        {"value": "cloudmonitor", "label": "云监控告警（SLB 等）", "count": 1},
    ]
    assert data["by_severity"] == [
        {"value": "P2", "label": "P2", "count": 2},
        {"value": "", "label": "未分级", "count": 1},
        {"value": "Critical", "label": "Critical", "count": 1},
    ]


@pytest.mark.django_db
def test_summary_is_global_and_empty_safe(api_client, seeded):
    """统计不随列表过滤变化；空库返回全 0 且来源仍列全。"""
    assert api_client.get(LIST_URL, {"source": "cloudmonitor"}).json()["count"] == 1
    assert api_client.get(SUMMARY_URL, {"source": "cloudmonitor"}).json()["total"] == 4

    Alarm.objects.all().delete()
    data = api_client.get(SUMMARY_URL).json()
    assert (data["total"], data["today"], data["by_severity"]) == (0, 0, [])
    assert [item["count"] for item in data["by_source"]] == [0, 0]
