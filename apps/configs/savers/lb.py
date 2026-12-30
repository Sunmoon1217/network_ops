"""负载均衡数据保存器 (LTM + GTM)"""

from logging import getLogger
from typing import Any

from .base import BaseSaver, as_list, status_enabled

logger = getLogger(__name__)


class LBVirtualServerSaver(BaseSaver):
    """虚拟服务器保存器。

    同一份 ``virtuals`` 产出里还嵌着 profiles / rules / persist，这三个模型
    （``LtmProfile`` / ``LtmIRule`` / ``LtmPersist``）是**设备级清单**、没有指向
    virtual server 的外键，所以在同一个 Saver 里一并落库，来源记进 ``raw``。
    """

    device_types = ["slb"]
    keys = ["virtuals"]
    model_paths = [
        "configs.models.LtmVirtualServer",
        "configs.models.LtmProfile",
        "configs.models.LtmIRule",
        "configs.models.LtmPersist",
    ]

    @staticmethod
    def _tmc_index(parsed_data: dict) -> dict[str, dict]:
        """TMC 对象按名字建索引，供无 destination 的 VS 回填地址端口"""
        index: dict[str, dict] = {}
        for t in as_list(parsed_data.get("tmc")):
            if isinstance(t, dict) and t.get("name") and t.get("tmc_address"):
                index[str(t["name"]).rsplit("/", 1)[-1]] = t
        return index

    def _save(self, device, parsed_data: dict) -> tuple[int, int]:
        from configs.models import LtmIRule, LtmPersist, LtmProfile, LtmVirtualServer
        from configs.serializers.config import LtmIRuleSerializer, LtmPersistSerializer, LtmProfileSerializer

        virtuals = as_list(parsed_data.get("virtuals"))
        if not virtuals:
            return (0, 0)

        tmc_index = self._tmc_index(parsed_data)

        vs_rows = []
        # profiles / rules / persist 是设备级清单：同一个名字被多个 virtual 引用时只留
        # 一条，按写入顺序后来者覆盖（与逐条 upsert 的语义一致，raw 记最后一次来源）
        profiles: dict[str, dict] = {}
        rules: dict[str, dict] = {}
        persists: dict[str, dict] = {}

        for vs in virtuals:
            name = self._leaf(vs.get("name"))
            if not name:
                continue
            snat = vs.get("snat") if isinstance(vs.get("snat"), dict) else {}
            vs_address = vs.get("vs_address", "")
            vs_port = vs.get("vs_port", "")
            protocol = vs.get("protocol", "")
            # 无 destination 的 TMC 形态 VS：地址端口回退到配套 TMC 对象（端口是
            # udp16384-32768 这类段，原样存）；优先按段内引用名，缺字段时按 <VS名>_VS_TMC_OBJ 命名约定
            if not vs_address:
                ref = self._leaf(vs.get("tmc_ref")) or f"{name}_VS_TMC_OBJ"
                t = tmc_index.get(ref)
                if t:
                    vs_address = t["tmc_address"]
                    vs_port = t.get("tmc_port") or vs_port
                    protocol = protocol or t.get("tmc_protocol") or ""
            vs_rows.append(
                {
                    "name": name,
                    "vs_address": vs_address,
                    "vs_port": vs_port,
                    "mask": vs.get("mask"),
                    "protocol": protocol,
                    # 双轨：新模板 enabled 0/1；手工 payload / 旧 config_json 给 status str
                    "status": "enabled" if status_enabled(vs, "status") else "disabled",
                    "source": vs.get("source"),
                    "pool": self._leaf(vs.get("pool")),
                    # 新模板把 snat 收进 source-address-translation 子块，这里兼容旧格式
                    "snat_type": snat.get("snat_type", vs.get("snat_type", "")),
                    "snat_pool": self._leaf(snat.get("snat_pool") or vs.get("snat_pool")),
                    "persist": self._extract_persist(vs.get("persist")),
                    "profiles": self._flatten_names(vs.get("profiles")),
                    "rules": self._flatten_names(vs.get("rules")),
                }
            )

            for raw in self._named_entries(vs.get("profiles")):
                profile_name = self._leaf(raw.get("name"))
                if profile_name:
                    profiles[profile_name] = {
                        "name": profile_name,
                        "type": self._basename(profile_name),
                        "raw": {**raw, "virtual_server": name},
                    }
            for rule_name in self._flatten_names(vs.get("rules")):
                rules[rule_name] = {
                    "name": rule_name,
                    "raw": {"name": rule_name, "virtual_server": name},
                }
            for raw in self._named_entries(vs.get("persist")):
                persist_name = self._leaf(raw.get("name"))
                if persist_name:
                    persists[persist_name] = {
                        "name": persist_name,
                        "type": self._basename(persist_name),
                        "raw": {**raw, "virtual_server": name},
                    }

        created, updated = self.bulk_upsert(LtmVirtualServer, device, vs_rows, key_fields=("name",), prune=True)
        for model, rows, serializer_cls in (
            (LtmProfile, list(profiles.values()), LtmProfileSerializer),
            (LtmIRule, list(rules.values()), LtmIRuleSerializer),
            (LtmPersist, list(persists.values()), LtmPersistSerializer),
        ):
            sub_created, sub_updated = self.bulk_upsert(model, device, rows, key_fields=("name",), serializer_cls=serializer_cls)
            if vs_rows:
                # 设备级清单：配置里不再引用的 profile / rule / persist 要删掉
                self.prune_missing(model, device, rows, key_fields=("name",))
            created += sub_created
            updated += sub_updated
        return (created, updated)

    def _flatten_names(self, value: Any) -> list[str]:
        """把 profiles / rules / persist 的多种产出形态拉平成名字列表。

        实测三种形态（`profiles` 是带 name 的 dict 列表、`rules` 是 name→list、
        `persist` 是 name→str）——TTP 单条命中会给 dict 而不是 list。样例见 handbook/ingest.md
        """
        names: list[str] = []
        for item in as_list(value):
            name = item.get("name") if isinstance(item, dict) else item
            candidates = [name] if isinstance(name, str) else as_list(name)
            names.extend(self._leaf(candidate) for candidate in candidates if candidate)
        return names

    def _named_entries(self, value: Any) -> list[dict]:
        """取出带有 name 的记录体，供 raw 字段留档（兼容 dict / list / 裸字符串）"""
        entries = []
        for item in as_list(value):
            if isinstance(item, dict) and item.get("name"):
                entries.append(item)
            elif isinstance(item, str) and item:
                entries.append({"name": item})
        return entries

    def _basename(self, name: str) -> str:
        """``/Common/http`` -> ``http``，用作 LtmProfile.type / LtmPersist.type"""
        return name.rstrip("/").rsplit("/", 1)[-1] or "unknown"

    def _extract_persist(self, value: Any) -> str | None:
        if not value:
            return None
        name = value.get("name") if isinstance(value, dict) else value
        return self._leaf(name) or None


class LBPoolSaver(BaseSaver):
    device_types = ["slb"]
    keys = ["pools"]
    model_paths = ["configs.models.LtmPool", "configs.models.LtmPoolMember"]

    def _save(self, device, parsed_data: dict) -> tuple[int, int]:
        from configs.models import LtmPool, LtmPoolMember

        pools = as_list(parsed_data.get("pools"))
        if not pools:
            return (0, 0)

        pool_rows = []
        member_rows = []

        for pool in pools:
            name = self._leaf(pool.get("name"))
            if not name:
                continue
            pool_rows.append(
                {
                    "name": name,
                    "mode": pool.get("mode", pool.get("load-balancing-mode", "")),
                    "monitors": self._leaf_list(pool.get("monitors") or pool.get("monitor")),
                }
            )

            seen: set[tuple[str, str]] = set()
            for member in as_list(pool.get("members")):
                if not isinstance(member, dict):
                    continue
                member_name = self._leaf(member.get("name"))
                if not member_name:
                    continue
                port = str(member.get("port") or "")
                # 同一节点可能在多个端口上做成员，唯一键是
                # (device, pool_name, name, port)，同组重复要先去掉
                if (member_name, port) in seen:
                    continue
                seen.add((member_name, port))
                member_rows.append({"pool_name": name, "name": member_name, "address": member.get("address", ""), "port": port})

        created, updated = self.bulk_upsert(LtmPool, device, pool_rows, key_fields=("name",), prune=True)

        # 成员按 (池名, 节点名, 端口) 设备级差量：配置里不再存在的池 / 成员一并删掉
        if member_rows:
            self.bulk_upsert(LtmPoolMember, device, member_rows, key_fields=("pool_name", "name", "port"), prune=True)
        elif pool_rows:
            self.prune_missing(LtmPoolMember, device, [], key_fields=("pool_name", "name", "port"))
        return (created, updated)


class LBSnatSaver(BaseSaver):
    device_types = ["slb"]
    keys = ["snat_pools", "snat"]
    model_paths = ["configs.models.LtmSNAT"]

    def _save(self, device, parsed_data: dict) -> tuple[int, int]:
        from configs.models import LtmSNAT

        snats = as_list(parsed_data.get("snat_pools") or parsed_data.get("snat"))
        if not snats:
            return (0, 0)

        created, updated = 0, 0
        key_rows = []
        for snat in snats:
            name = self._leaf(snat.get("name"))
            if not name:
                continue
            key_rows.append({"name": name})
            _, is_created = LtmSNAT.objects.update_or_create(
                device=device,
                name=name,
                defaults={"address": self._leaf(snat.get("address"))},
            )
            created += 1 if is_created else 0
            updated += 0 if is_created else 1
        if key_rows:
            self.prune_missing(LtmSNAT, device, key_rows, key_fields=("name",))
        return (created, updated)


class GTMWideipSaver(BaseSaver):
    device_types = ["gslb"]
    keys = ["wideips"]
    model_paths = ["configs.models.GtmWideip"]

    def _save(self, device, parsed_data: dict) -> tuple[int, int]:
        from configs.models import GtmWideip

        wideips = as_list(parsed_data.get("wideips"))
        if not wideips:
            return (0, 0)

        created, updated = 0, 0
        key_rows = []
        for w in wideips:
            name = self._leaf(w.get("wideip_name") or w.get("name"))
            rtype = self._leaf(w.get("wideip_type") or w.get("rypte"))
            if not name:
                continue
            key_rows.append({"name": name, "rtype": rtype})
            _, is_created = GtmWideip.objects.update_or_create(
                device=device,
                name=name,
                rtype=rtype,
                defaults={
                    # f5_gtm.ttp 产出的键是 wideip_type / wideip_lbmode，不是 rtype / lb_mode
                    "lb_mode": w.get("wideip_lbmode", w.get("lb_mode", "")),
                    "pools": self._normalize_pools(w.get("pools", [])),
                },
            )
            created += 1 if is_created else 0
            updated += 0 if is_created else 1
        if key_rows:
            self.prune_missing(GtmWideip, device, key_rows, key_fields=("name", "rtype"))
        return (created, updated)

    def _normalize_pools(self, pools_raw: object) -> list[dict]:
        """wideip 的关联池 → `[{"name", "order", "ratio"}, ...]`。

        每个池自带 `pool_order` / `pool_ratio`（同一池被不同 wideip 引用时权重不同），
        必须跟着 wideip 走；缺省按 F5 语义兜底 order=0、ratio=1。
        """
        if isinstance(pools_raw, str):
            items: list = [pools_raw]
        elif isinstance(pools_raw, list):
            items = pools_raw
        else:
            items = []

        pools = []
        for item in items:
            if isinstance(item, dict):
                pool_name = self._leaf(item.get("pool_name") or item.get("name"))
                order = self._safe_int(item.get("pool_order"))
                ratio = self._safe_int(item.get("pool_ratio"))
            else:
                pool_name, order, ratio = self._leaf(item), None, None
            if not pool_name:
                continue
            # 显式 0 必须留住（order=0 是合法值），只有 None 才兜底
            pools.append(
                {
                    "name": pool_name,
                    "order": 0 if order is None else order,
                    "ratio": 1 if ratio is None else ratio,
                }
            )
        return pools


class GtmDatacenterSaver(BaseSaver):
    """GTM 数据中心保存器。"""

    device_types = ["gslb"]
    keys = ["datacenters"]
    model_paths = ["configs.models.GtmDatacenter"]

    def _save(self, device, parsed_data: dict) -> tuple[int, int]:
        from configs.models import GtmDatacenter
        from configs.serializers.config import GtmDatacenterSerializer

        created, updated = 0, 0
        key_rows = []
        for dc in as_list(parsed_data.get("datacenters")):
            name = self._leaf(dc.get("name"))
            if not name:
                continue
            key_rows.append({"name": name})
            is_new = self.upsert(GtmDatacenterSerializer, GtmDatacenter, device, {"name": name}, {"name": name})
            created += 1 if is_new else 0
            updated += 0 if is_new else 1
        if key_rows:
            self.prune_missing(GtmDatacenter, device, key_rows, key_fields=("name",))
        return (created, updated)


class GtmServerSaver(BaseSaver):
    """GTM 服务器保存器，连带保存其 virtual-servers 子块。"""

    device_types = ["gslb"]
    keys = ["servers"]
    model_paths = ["configs.models.GtmServer", "configs.models.GtmVServer"]

    def _save(self, device, parsed_data: dict) -> tuple[int, int]:
        from configs.models import GtmServer, GtmVServer
        from configs.serializers.config import GtmServerSerializer, GtmVServerSerializer

        servers = as_list(parsed_data.get("servers"))
        if not servers:
            return (0, 0)

        server_rows = []
        pending_vservers: list[tuple[str, dict]] = []
        for srv in servers:
            name = self._leaf(srv.get("server_name"))
            if not name:
                continue
            server_rows.append(
                {
                    "name": name,
                    "datacenter": self._leaf(srv.get("datacenter")),
                    "monitor": self._leaf(srv.get("server_monitor")),
                    "server_type": srv.get("server_type") or "",
                }
            )
            # virtual-servers 是 servers 的子 group：一个 server 下挂多个 vserver
            for vs in as_list(srv.get("virtual_servers")):
                vs_name = self._leaf(vs.get("vs_name"))
                if vs_name:
                    pending_vservers.append((name, vs))

        created, updated = self.bulk_upsert(GtmServer, device, server_rows, key_fields=("name",), serializer_cls=GtmServerSerializer, prune=True)

        # 父记录批量写完后一次取回 pk，避免逐条查询
        server_ids = dict(GtmServer.objects.filter(device=device).values_list("name", "pk"))
        vs_rows = []
        for server_name, vs in pending_vservers:
            server_pk = server_ids.get(server_name)
            if server_pk is None:
                continue
            vs_rows.append(
                {
                    # server 给序列化器，server_id 只用于批量 upsert 的键（免掉一次 FK 查询）
                    "server": server_pk,
                    "server_id": server_pk,
                    "name": self._leaf(vs.get("vs_name")),
                    "ip_address": vs.get("vs_address") or None,
                    "port": str(vs.get("vs_port") or ""),
                    "monitor": self._leaf(vs.get("vs_monitor")),
                    # 模板 enabled 0/1；手工 payload 退回 status 键
                    "enabled": status_enabled(vs, "status"),
                }
            )

        sub_created, sub_updated = self.bulk_upsert(
            GtmVServer,
            device,
            vs_rows,
            key_fields=("server_id", "name"),
            serializer_cls=GtmVServerSerializer,
        )
        if server_rows:
            self.prune_missing(GtmVServer, device, vs_rows, key_fields=("server_id", "name"))
        return (created + sub_created, updated + sub_updated)


class GtmPoolSaver(BaseSaver):
    """GTM 池保存器，成员落 JSON 字段。"""

    device_types = ["gslb"]
    keys = ["pools"]
    model_paths = ["configs.models.GtmPool"]

    def _save(self, device, parsed_data: dict) -> tuple[int, int]:
        from configs.models import GtmPool
        from configs.serializers.config import GtmPoolSerializer

        created, updated = 0, 0
        key_rows = []
        for pool in as_list(parsed_data.get("pools")):
            name = self._leaf(pool.get("pool_name"))
            if not name:
                continue
            key_rows.append({"name": name})
            monitor = self._leaf(pool.get("pool_monitor"))
            payload = {
                "name": name,
                "lb_mode": pool.get("preferred") or "round-robin",
                "alternate_mode": pool.get("alternate-mode") or "round-robin",
                "fallback_mode": pool.get("fallback-mode") or "return-to-dns",
                "ttl": self._safe_int(pool.get("ttl")) or 30,
                "monitor": [monitor] if monitor else [],
                "members": self._normalize_members(pool),
                "enabled": status_enabled(pool, "pool_status"),
            }
            # fallback_ip 是 GenericIPAddressField，空串会被序列化器判为非法
            fallback_ip = pool.get("fallback-ip")
            if fallback_ip:
                payload["fallback_ip"] = fallback_ip
            is_new = self.upsert(GtmPoolSerializer, GtmPool, device, {"name": name}, payload)
            created += 1 if is_new else 0
            updated += 0 if is_new else 1
        if key_rows:
            self.prune_missing(GtmPool, device, key_rows, key_fields=("name",))
        return (created, updated)

    def _normalize_members(self, pool: dict) -> list[dict]:
        members = []
        for member in as_list(pool.get("members")):
            server = self._leaf(member.get("server_name"))
            if not server:
                continue
            # 显式 0 必须留住（ratio=0 = 不参与调度），只有缺值才兜底
            order = self._safe_int(member.get("member_order"))
            ratio = self._safe_int(member.get("member_ratio"))
            members.append(
                {
                    "server": server,
                    "vserver": self._leaf(member.get("vs_name")),
                    # 双轨：新模板 enabled 0/1；手工 payload 给 status / 旧模板给 member_status
                    "status": "enabled" if status_enabled(member, "member_status", "status") else "disabled",
                    "order": 0 if order is None else order,
                    "ratio": 1 if ratio is None else ratio,
                    "monitor": self._leaf(member.get("member_monitor")),
                }
            )
        return members
