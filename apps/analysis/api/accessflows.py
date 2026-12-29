"""``/api/analysis/access-flows/``：访问流（策略展开结果）的只读查询。

只返回至少有一条命中的流（命中即生效，重建在组事务里删旧写新）；
写库由 worker 按策略直接完成，改数据要重建源头的策略再 ``manage.py rebuild access-flows``。
过滤参数 ``?device=`` / ``?policy=`` / ``?action=`` / ``?src=`` / ``?dst=`` / ``?service=`` /
``?search=`` 都命中索引或行字段（src / dst / service 与策略列表同口径的独立过滤）。
"""

from django.db.models import Prefetch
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

    def _active_hits(self, obj: AccessFlow):
        return list(obj.hits.all())

    def get_contexts(self, obj: AccessFlow) -> dict[str, dict]:
        return {f"{hit.policy.device_id}:{hit.policy.policy_pk}": hit.policy.context for hit in self._active_hits(obj)}

    def get_device_ids(self, obj: AccessFlow) -> list[int]:
        return sorted({hit.policy.device_id for hit in self._active_hits(obj)})

    def get_policy_ids(self, obj: AccessFlow) -> list[int]:
        return sorted({hit.policy.policy_pk for hit in self._active_hits(obj)})


class AccessFlowViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = AccessFlowSerializer
    search_fields = ("src_ip", "dst_ip", "src_range_end", "dst_range_end", "protocol", "port", "port2", "service_name")
    ordering_fields = ("src_ip", "dst_ip", "protocol", "port", "service_name", "action", "updated_at")

    def get_queryset(self):
        # 流表只增不删：按维护好的 has_hit 标记走复合索引（has_hit, -created_at, -id）过滤空流
        queryset = AccessFlow.objects.filter(has_hit=True)
        device = self._int_param("device")
        policy = self._int_param("policy")
        if device is not None or policy is not None:
            # 设备/策略过滤由命中侧驱动，避免对全表做相关子查询
            hits = AccessFlowHit.objects.all()
            if device is not None:
                hits = hits.filter(policy__device_id=device)
            if policy is not None:
                hits = hits.filter(policy__policy_pk=policy)
            queryset = queryset.filter(key_hash__in=hits.values("flow_key_id"))
        action = self.request.query_params.get("action")
        if action:
            if action not in ("allow", "deny"):
                raise ValidationError({"action": "必须是 allow 或 deny"})
            queryset = queryset.filter(action=action)
        # 源地址 / 目的地址 / 服务端口分开过滤（与策略列表同一组参数名）
        src = (self.request.query_params.get("src") or "").strip()
        dst = (self.request.query_params.get("dst") or "").strip()
        service = (self.request.query_params.get("service") or "").strip()
        if src:
            queryset = queryset.filter(self._addr_q("src", src))
        if dst:
            queryset = queryset.filter(self._addr_q("dst", dst))
        if service:
            queryset = queryset.filter(self._service_q(service))
        hits_prefetch = Prefetch("hits", queryset=AccessFlowHit.objects.select_related("policy").order_by("policy__device_id", "policy__policy_pk"))
        return queryset.prefetch_related(hits_prefetch)

    @staticmethod
    def _addr_q(side: str, term: str):
        """地址侧按 ip / 结束地址子串匹配；`ip/前缀` 输入拆开同时匹配（前缀是整数）。"""
        from django.db.models import Q

        q = Q(**{f"{side}_ip__icontains": term}) | Q(**{f"{side}_range_end__icontains": term})
        if "/" in term:
            ip, _, prefix = term.partition("/")
            if ip and prefix.isdigit():
                q |= Q(**{f"{side}_ip__icontains": ip, f"{side}_prefix": int(prefix)})
        return q

    @staticmethod
    def _service_q(term: str):
        """服务按服务名 / 协议 / 起止端口子串匹配；`协议/端口` 展示串拆开同时匹配。"""
        from django.db.models import Q

        q = Q(service_name__icontains=term) | Q(protocol__icontains=term) | Q(port__icontains=term) | Q(port2__icontains=term)
        if "/" in term:
            proto, _, port = term.partition("/")
            if proto and port:
                q |= Q(protocol__icontains=proto, port__icontains=port)
                start, sep, end = port.partition("-")
                if sep and start and end:
                    q |= Q(protocol__icontains=proto, port__icontains=start, port2__icontains=end)
        return q

    def _int_param(self, name: str) -> int | None:
        raw = self.request.query_params.get(name)
        if raw in (None, ""):
            return None
        try:
            return int(raw)
        except ValueError:
            raise ValidationError({name: "必须是整数 ID"}) from None
