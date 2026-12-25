"""``/api/analysis/access-flows/``：访问流（策略展开结果）的只读查询。

唯一写入口是 access_flow_consumer；改数据要重建源头的策略再 ``manage.py rebuild access-flows``。
过滤参数 ``?device=`` / ``?policy=`` / ``?action=`` / ``?search=`` 都命中索引。
"""

from django.db.models import Exists, OuterRef, Prefetch
from rest_framework import serializers, viewsets
from rest_framework.exceptions import ValidationError

from analysis.models import AccessFlow, AccessFlowHit


class AccessFlowSerializer(serializers.ModelSerializer):
    # contexts / device_ids / policy_ids 由 AccessFlowHit join AccessFlowPolicy 组装，
    # 对外形状与旧 JSON 字段一致
    contexts = serializers.SerializerMethodField()
    device_ids = serializers.SerializerMethodField()
    policy_ids = serializers.SerializerMethodField()

    class Meta:
        model = AccessFlow
        fields = (
            "id",
            "src_ip",
            "src_prefix",
            "src_range_end",
            "dst_ip",
            "dst_prefix",
            "dst_range_end",
            "protocol",
            "port",
            "port2",
            "service_name",
            "action",
            "contexts",
            "device_ids",
            "policy_ids",
            "created_at",
            "updated_at",
        )

    def get_contexts(self, obj: AccessFlow) -> dict[str, dict]:
        return {f"{hit.policy.device_id}:{hit.policy.policy_pk}": hit.policy.context for hit in obj.hits.all()}

    def get_device_ids(self, obj: AccessFlow) -> list[int]:
        return sorted({hit.policy.device_id for hit in obj.hits.all()})

    def get_policy_ids(self, obj: AccessFlow) -> list[int]:
        return sorted({hit.policy.policy_pk for hit in obj.hits.all()})


class AccessFlowViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = AccessFlowSerializer
    search_fields = ("src_ip", "dst_ip", "src_range_end", "dst_range_end", "protocol", "port", "port2", "service_name")
    ordering_fields = ("src_ip", "dst_ip", "protocol", "port", "service_name", "action", "updated_at")

    def get_queryset(self):
        queryset = AccessFlow.objects.all()
        device = self._int_param("device")
        policy = self._int_param("policy")
        if device is not None or policy is not None:
            hits = AccessFlowHit.objects.filter(flow_key_id=OuterRef("key_hash"))
            if device is not None:
                hits = hits.filter(policy__device_id=device)
            if policy is not None:
                hits = hits.filter(policy__policy_pk=policy)
            queryset = queryset.filter(Exists(hits))
        action = self.request.query_params.get("action")
        if action:
            if action not in ("allow", "deny"):
                raise ValidationError({"action": "必须是 allow 或 deny"})
            queryset = queryset.filter(action=action)
        hits_prefetch = Prefetch("hits", queryset=AccessFlowHit.objects.select_related("policy").order_by("policy__device_id", "policy__policy_pk"))
        return queryset.prefetch_related(hits_prefetch)

    def _int_param(self, name: str) -> int | None:
        raw = self.request.query_params.get(name)
        if raw in (None, ""):
            return None
        try:
            return int(raw)
        except ValueError:
            raise ValidationError({name: "必须是整数 ID"}) from None
