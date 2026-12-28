"""空流回收：只删无命中且超过冷却期的流；有命中/新流/仍 has_hit 的保留。"""

from datetime import timedelta

import pytest
from django.utils import timezone

from analysis.flow_prune import prune_orphan_flows
from analysis.models import AccessFlow, AccessFlowHit, AccessFlowPolicy
from assets.models import Device


def _flow(src: str, *, has_hit: bool = False) -> AccessFlow:
    return AccessFlow.objects.create(
        src_ip=src,
        src_prefix=32,
        dst_ip="10.0.0.2",
        dst_prefix=32,
        protocol="tcp",
        port="80",
        action="allow",
        has_hit=has_hit,
    )


@pytest.mark.django_db
def test_prune_removes_only_old_hitless_flows():
    device = Device.objects.create(hostname="_t_prune_only_old", device_type="firewall")
    old_orphan = _flow("10.1.0.1")
    old_hit = _flow("10.1.0.2", has_hit=True)
    fresh_orphan = _flow("10.1.0.3")
    policy = AccessFlowPolicy.objects.create(device_id=device.pk, policy_pk=1, context={}, signature="sig")
    AccessFlowHit.objects.create(flow_key=old_hit, policy=policy)
    old_time = timezone.now() - timedelta(days=30)
    AccessFlow.objects.filter(pk__in=[old_orphan.pk, old_hit.pk]).update(created_at=old_time)

    deleted = prune_orphan_flows(grace_days=7, sleep_seconds=0)

    assert deleted == 1
    assert not AccessFlow.objects.filter(pk=old_orphan.pk).exists()
    assert AccessFlow.objects.filter(pk=old_hit.pk).exists(), "有命中的流不能删"
    assert AccessFlow.objects.filter(pk=fresh_orphan.pk).exists(), "冷却期内的新流不能删"


@pytest.mark.django_db
def test_prune_skips_old_flow_still_referenced_without_has_hit_flag():
    """has_hit=False 但仍有命中的脏流（标记滞后）也不能删（NOT EXISTS 兜底）。"""
    device = Device.objects.create(hostname="_t_prune_dirty_flag", device_type="firewall")
    dirty = _flow("10.1.1.1", has_hit=False)
    policy = AccessFlowPolicy.objects.create(device_id=device.pk, policy_pk=1, context={}, signature="sig")
    AccessFlowHit.objects.create(flow_key=dirty, policy=policy)
    AccessFlow.objects.filter(pk=dirty.pk).update(created_at=timezone.now() - timedelta(days=30))

    assert prune_orphan_flows(grace_days=7, sleep_seconds=0) == 0
    assert AccessFlow.objects.filter(pk=dirty.pk).exists()
