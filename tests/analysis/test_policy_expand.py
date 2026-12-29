"""策略展开（analysis.policy_expand）：归一化、笛卡尔积、合并入库、上下文摘除与重建。

守护的语义：

- 唯一键**十元组**的归一化规则（四形态地址 + 三段服务 + action，NULL 哨兵坑不存在）；
- 同一键跨设备/跨策略聚合进一行 ``contexts``（键带策略主键，同设备重复策略不互覆盖）；
- 同五元组按 action 分行（allow / deny 是两条独立的流——「遗漏」与「多开」审计各对照一行）；
- 先查后合并的幂等性（跑两遍与跑一遍一致）——这是 acks_late 重放不脏数据的地基；
- 摘除按设备前缀剥离、空行删除；整设备重建 = 摘旧 + 写新，同一事务。
"""

import ipaddress
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import IntegrityError, transaction

from analysis.models import AccessFlow, AccessFlowHit, AccessFlowPolicy, flow_key_hash
from analysis.policy_expand import (
    ANY,
    ANY_ADDR,
    _ensure_flow_keys,
    collect_device_flows,
    expand_policy,
    rebuild_device,
    remove_device_context,
    service_parts,
    upsert_flows,
)
from assets.models import Device
from configs.models import AddressBook, Policy, Service

# 造数据助手


def _device(hostname: str) -> Device:
    return Device.objects.create(hostname=hostname, device_type="firewall")


def _host(device: Device, ip: str) -> AddressBook:
    version = ipaddress.ip_address(ip).version
    return AddressBook.objects.create(
        device=device,
        name=f"h-{ip}",
        address_type="subnet",
        ip_start=ip,
        ip_end=ip,
        ip_netmask="32" if version == 4 else "128",
    )


def _domain(device: Device, host: str) -> AddressBook:
    return AddressBook.objects.create(device=device, name=f"d-{host}", address_type="host", host=host)


def _subnet(device: Device, cidr: str) -> AddressBook:
    network = ipaddress.ip_network(cidr, strict=False)
    return AddressBook.objects.create(
        device=device,
        name=f"s-{cidr}",
        address_type="subnet",
        ip_start=str(network.network_address),
        ip_end=str(network.broadcast_address),
        ip_netmask=str(network.prefixlen),
    )


def _range(device: Device, start: str, end: str) -> AddressBook:
    return AddressBook.objects.create(device=device, name=f"r-{start}-{end}", address_type="range", ip_start=start, ip_end=end)


def _group(device: Device, name: str, children: tuple[AddressBook, ...] = ()) -> AddressBook:
    group = AddressBook.objects.create(device=device, name=name, address_type="addressbook")
    for child in children:
        AddressBook.objects.filter(pk=child.pk).update(parent=group)
    return group


def _service(device: Device, name: str, protocol: str = "tcp", port: str = "", port2: str = "") -> Service:
    return Service.objects.create(device=device, name=name, protocol=protocol, port=port, port2=port2)


def _policy(device: Device, pid: str, *, src=(), dst=(), svc=(), order: int = 0) -> Policy:
    policy = Policy.objects.create(device=device, policy_id=pid, order=order, name=f"p-{pid}")
    if src:
        policy.source_addresses.set(src)
    if dst:
        policy.destination_addresses.set(dst)
    if svc:
        policy.services.set(svc)
    return policy


def _device_rows(device: Device):
    return AccessFlow.objects.filter(hits__policy__device_id=device.pk).distinct()


def _key(row: AccessFlow) -> tuple:
    return (
        row.src_ip,
        row.src_prefix,
        row.src_range_end,
        row.dst_ip,
        row.dst_prefix,
        row.dst_range_end,
        row.protocol,
        row.port,
        row.port2,
        row.service_name,
        row.action,
    )


# 归一化：唯一键的十一个字段


@pytest.mark.django_db
def test_host_subnet_range_forms_map_to_expected_key():
    """单 IP / 子网 / 范围三种形态各自落到 ip/prefix/range_end 的预期组合"""
    device = _device("_t_af_form")
    host = _host(device, "10.0.0.1")
    subnet, rng = _subnet(device, "10.0.0.0/24"), _range(device, "10.1.1.1", "10.1.1.9")
    service = _service(device, "web", protocol="tcp", port="80", port2="8080")
    _policy(device, "1", src=(host,), dst=(subnet, rng), svc=(service,))
    rebuild_device(device)

    keys = {_key(row) for row in _device_rows(device)}
    # 源=单 IP：前缀取满 32；目的=子网：前缀 24；目的=范围：prefix 0 + range_end 非空
    assert ("10.0.0.1", 32, "", "10.0.0.0", 24, "", "tcp", "80", "8080", "", "allow") in keys
    assert ("10.0.0.1", 32, "", "10.1.1.1", 0, "10.1.1.9", "tcp", "80", "8080", "", "allow") in keys


@pytest.mark.django_db
def test_ipv6_spelling_variants_share_one_key():
    """IPv6 大小写 / 展开写法必须归一到同一个键（否则跨设备聚合直接失效）"""
    device = _device("_t_af_v6")
    src = _host(device, "2001:DB8::1")
    also = _host(device, "2001:db8:0000:0000:0000:0000:0000:0001")
    dst = _host(device, "2001:db8::2")
    _policy(device, "1", src=(src, also), dst=(dst,))
    rebuild_device(device)

    rows = list(_device_rows(device))
    assert len(rows) == 1, "两种写法是同一条流，不该落两行"
    assert rows[0].src_ip == "2001:db8::1"


@pytest.mark.django_db
def test_empty_dimensions_fall_back_to_any():
    """三个维度都空 → 任意×任意×任意；空值不走 NULL，走哨兵（约束仍然生效）"""
    device = _device("_t_af_any")
    _policy(device, "1")
    rebuild_device(device)

    row = _device_rows(device).get()
    assert (row.src_ip, row.src_prefix, row.src_range_end) == ANY_ADDR
    assert (row.dst_ip, row.dst_prefix, row.dst_range_end) == ANY_ADDR
    assert (row.protocol, row.port, row.port2) == (ANY, "", "")


@pytest.mark.django_db
def test_addressbook_group_expands_members_and_empty_group_is_any():
    """组展开成员；空组（占位记录）按 any——宁可保守也不静默丢策略"""
    device = _device("_t_af_group")
    m1, m2 = _host(device, "192.0.2.1"), _host(device, "192.0.2.2")
    filled = _group(device, "web-servers", (m1, m2))
    empty = _group(device, "placeholder")
    dst = _host(device, "10.0.0.1")
    _policy(device, "1", src=(filled, empty), dst=(dst,))
    rebuild_device(device)

    src_ips = {row.src_ip for row in _device_rows(device)}
    assert src_ips == {"192.0.2.1", "192.0.2.2", "0.0.0.0"}, "空组成员缺席时按 any 兜底"


@pytest.mark.django_db
def test_duplicate_policies_on_same_device_keep_separate_contexts():
    """同一设备上内容重复的两条策略：contexts 各占一键（多开审计的数据来源），
    device_ids 去重成单元素、policy_ids 记两条"""
    device = _device("_t_af_dup")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    svc = _service(device, "http", protocol="tcp", port="80")
    first = _policy(device, "100", src=(src,), dst=(dst,), svc=(svc,), order=0)
    second = _policy(device, "101", src=(src,), dst=(dst,), svc=(svc,), order=1)

    rebuild_device(device)

    row = AccessFlow.objects.get()
    hits = list(row.hits.values_list("policy__device_id", "policy__policy_pk"))
    assert set(hits) == {(device.pk, first.pk), (device.pk, second.pk)}
    assert {hit[0] for hit in hits} == {device.pk}, "同一台设备只该出现一次"
    assert sorted(hit[1] for hit in hits) == sorted([first.pk, second.pk])


def test_service_parts_normalization():
    """服务四段：icmp 无端口两段皆空、前导零归一、port2 与 port 相同视作单端口"""
    plain = Service(device=None, protocol="TCP", port="080", port2="")
    assert service_parts(plain) == ("tcp", "80", "", "")

    same = Service(device=None, protocol="tcp", port="443", port2="443")
    assert service_parts(same) == ("tcp", "443", "", "")

    span = Service(device=None, protocol="udp", port="8000", port2="8080")
    assert service_parts(span) == ("udp", "8000", "8080", "")

    icmp = Service(device=None, protocol="icmp", port="", port2="")
    assert service_parts(icmp) == ("icmp", "", "", "")

    # 存量行可能带着模板误抓的 type 值（icmp type 8 → port=8）：出口处归一成无端口
    icmp_typed = Service(device=None, protocol="icmp", port="8", port2="")
    assert service_parts(icmp_typed) == ("icmp", "", "", "")

    # 占位行以服务名作为解析依据：名字进键，不与真正的 any 流混键
    builtin = Service(device=None, name="DNS", protocol="any", placeholder=True)
    assert service_parts(builtin) == ("any", "", "", "dns")


def test_protocol_choices_match_service_model():
    """AccessFlow 的 protocol 取值必须与 assets.Service 同一套（两边各自声明，防漂移）"""
    service_choices = set(Service._meta.get_field("protocol").choices)
    assert set(AccessFlow.PROTOCOL_CHOICES) == service_choices


# 展开与合并


@pytest.mark.django_db
def test_expand_is_cartesian_product_with_single_context():
    device = _device("_t_af_cart")
    srcs = (_host(device, "10.0.0.1"), _host(device, "10.0.0.2"))
    dsts = (_host(device, "10.0.1.1"), _host(device, "10.0.1.2"))
    svc = _service(device, "http", protocol="tcp", port="80")
    policy = _policy(device, "1", src=srcs, dst=dsts, svc=(svc,))

    flows = expand_policy(policy)

    assert len(flows) == 4  # 2 × 2 × 1
    context_key = f"{device.pk}:{policy.pk}"
    assert all(list(flow["contexts"]) == [context_key] for flow in flows)
    context = flows[0]["contexts"][context_key]
    assert context["hostname"] == device.hostname
    assert context["policy_id"] == "1"
    assert context["action"] == "allow"


@pytest.mark.django_db
def test_device_policy_hashes_stable_and_track_changes():
    """对象 hash（addressbook/service）+ policy 引用它们：任一对象变化都传导到策略签名。"""
    from configs.signature import address_book_hash, device_policy_hashes, service_hash

    device = _device("_t_af_sig")
    child = _host(device, "10.0.0.1")
    group = _group(device, "grp", (child,))
    dst = _host(device, "10.0.0.2")
    svc = _service(device, "http", protocol="tcp", port="80")
    policy = _policy(device, "1", src=(group,), dst=(dst,), svc=(svc,))

    first = device_policy_hashes(device)
    assert device_policy_hashes(device) == first
    assert set(first) == {policy.pk}
    group_hash = address_book_hash(group)
    service_sig = service_hash(svc)

    extra = _host(device, "10.0.0.9")
    AddressBook.objects.filter(pk=extra.pk).update(parent=group)
    group = AddressBook.objects.get(pk=group.pk)
    assert address_book_hash(group) != group_hash, "地址组新增成员应改变对象 hash"
    second = device_policy_hashes(device)
    assert second != first, "引用对象 hash 变化应传导到策略签名"

    Policy.objects.filter(pk=policy.pk).update(enabled=False)
    third = device_policy_hashes(device)
    assert third != second, "策略 context 变化应改变签名"

    Service.objects.filter(pk=svc.pk).update(port="8080")
    assert service_hash(Service.objects.get(pk=svc.pk)) != service_sig, "服务端口变化应改变对象 hash"
    assert device_policy_hashes(device) != third, "服务 hash 变化应传导到策略签名"


def test_policy_hash_excludes_policy_pk_but_context_keeps_it():
    """策略 hash 是内容版本：两个仅 pk 不同的同内容策略 hash 相同；快照 context 仍带 policy_pk。"""
    from types import SimpleNamespace

    from configs.signature import context_of, policy_hash

    class _Books:
        def __init__(self, items):
            self._items = items

        def all(self):
            return list(self._items)

    device = SimpleNamespace(pk=1, hostname="fw-1")
    first = SimpleNamespace(
        pk=10,
        device=device,
        device_id=1,
        policy_id="p1",
        name="allow web",
        action="allow",
        order=0,
        enabled=True,
        source_addresses=_Books([]),
        destination_addresses=_Books([]),
        services=_Books([]),
    )
    second = SimpleNamespace(**{**vars(first), "pk": 20})

    assert policy_hash(first) == policy_hash(second), "pk 不进 hash"
    assert context_of(first)["policy_pk"] == 10
    assert context_of(second)["policy_pk"] == 20


@pytest.mark.django_db
def test_apply_policy_replaces_only_target_policy():
    """策略级写库：变化策略按新 hash 版本写入并清旧 hash，未变策略命中保留。"""
    from analysis.policy_expand import apply_policy, delete_policy_state
    from configs.signature import policy_hash

    device = _device("_t_af_delta")
    src1, src2, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.5"), _host(device, "10.0.0.2")
    svc = _service(device, "http", protocol="tcp", port="80")
    policy1 = _policy(device, "1", src=(src1,), dst=(dst,), svc=(svc,))
    policy2 = _policy(device, "2", src=(src2,), dst=(dst,), svc=(svc,), order=1)
    rebuild_device(device)

    new_src = _host(device, "10.0.0.9")
    policy1.source_addresses.set([new_src])
    policy1 = Policy.objects.get(pk=policy1.pk)
    # 重新从模型取 prefetch 后的对象用于展开
    from configs.signature import device_policies

    loaded = device_policies(device).get(pk=policy1.pk)
    new_sig = policy_hash(loaded)
    result = apply_policy(device, loaded, new_sig, check_current=False)

    assert result.applied is True
    assert set(AccessFlow.objects.filter(hits__policy__policy_pk=policy1.pk).values_list("src_ip", flat=True)) == {"10.0.0.9"}
    assert AccessFlowHit.objects.filter(policy__policy_pk=policy1.pk).count() == 1
    assert set(AccessFlow.objects.filter(hits__policy__policy_pk=policy2.pk).values_list("src_ip", flat=True)) == {"10.0.0.5"}

    # 删除策略：命中与快照消失、空流 has_hit 回落 False，另一条策略不动
    flow2 = AccessFlow.objects.get(src_ip="10.0.0.5")
    delete_policy_state(device.pk, [policy2.pk])
    assert not AccessFlowHit.objects.filter(policy__policy_pk=policy2.pk).exists()
    assert not AccessFlowPolicy.objects.filter(device_id=device.pk, policy_pk=policy2.pk).exists()
    flow2.refresh_from_db()
    assert flow2.has_hit is False
    assert set(AccessFlow.objects.filter(hits__policy__device_id=device.pk).values_list("src_ip", flat=True)) == {"10.0.0.9"}


@pytest.mark.django_db
def test_upsert_merges_same_key_across_devices():
    """跨设备同键聚合成一行：contexts 两条、device_ids 两台——聚合审计的前提"""
    key = ("10.0.0.1", 32, "", "10.0.0.2", 32, "", "tcp", "80", "", "", "allow")
    flows = []
    for index, hostname in enumerate(("_t_af_m1", "_t_af_m2"), start=1):
        device = _device(hostname)
        context = {
            "device_id": device.pk,
            "hostname": hostname,
            "policy_pk": index,
            "policy_id": str(index),
            "name": "p",
            "action": "allow",
            "order": 0,
            "enabled": True,
        }
        flows.append({"key": key, "contexts": {f"{device.pk}:{index}": context}})

    assert upsert_flows(flows) == (1, 0)
    row = AccessFlow.objects.get()
    assert row.hits.count() == 2
    assert sorted(row.hits.values_list("policy__device_id", flat=True)) == sorted([device.pk for device in Device.objects.filter(hostname__in=("_t_af_m1", "_t_af_m2"))])
    assert sorted(row.hits.values_list("policy__policy_pk", flat=True)) == [1, 2]


@pytest.mark.django_db
def test_upsert_is_idempotent():
    """重复投递（acks_late 重放）必须收敛：第二遍既不新建也不更新"""
    device = _device("_t_af_idem")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    svc = _service(device, "http", protocol="tcp", port="80")
    _policy(device, "1", src=(src,), dst=(dst,), svc=(svc,))
    flows = collect_device_flows(device)

    first = upsert_flows(flows)
    second = upsert_flows(flows)

    assert first[0] == 1
    assert second == (0, 0), "同一份数据再跑一遍不该有变化"
    assert AccessFlow.objects.count() == 1


@pytest.mark.django_db
def test_unique_constraint_rejects_duplicate_key():
    """同键重复创建被拒绝：11 列唯一约束已删，唯一性由 save() 补齐的 key_hash 唯一索引拦截"""
    AccessFlow.objects.create(
        src_ip="10.0.0.1",
        src_prefix=32,
        dst_ip="10.0.0.2",
        dst_prefix=32,
        protocol="tcp",
        port="80",
        action="allow",
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        AccessFlow.objects.create(
            src_ip="10.0.0.1",
            src_prefix=32,
            dst_ip="10.0.0.2",
            dst_prefix=32,
            protocol="tcp",
            port="80",
            action="allow",
        )


@pytest.mark.django_db
def test_ensure_flow_keys_ignores_existing_rows():
    """批量 INSERT IGNORE 的去重只靠 key_hash 唯一索引（11 列唯一约束已删）：同键写两遍只有一行

    新建计数只在 MySQL 下统计，这里只断言第二遍为零与最终行数。
    """
    key = ("10.0.0.1", 32, "", "10.0.0.2", 32, "", "tcp", "80", "", "", "allow")

    _ensure_flow_keys([key, key])
    _, second_created = _ensure_flow_keys([key])

    assert second_created == 0
    assert AccessFlow.objects.filter(key_hash=flow_key_hash(key)).count() == 1


@pytest.mark.django_db
def test_unique_constraint_allows_same_key_different_action():
    """十元组约束的核心语义：同五元组的 allow 行与 deny 行**必须**能共存——
    「遗漏」审计拿 allow 行对照应放、「多开」拿 deny 行对照应拒，混一行两审计互斥"""
    AccessFlow.objects.create(
        src_ip="10.0.0.1",
        src_prefix=32,
        dst_ip="10.0.0.2",
        dst_prefix=32,
        protocol="tcp",
        port="80",
        action="allow",
    )
    deny = AccessFlow.objects.create(
        src_ip="10.0.0.1",
        src_prefix=32,
        dst_ip="10.0.0.2",
        dst_prefix=32,
        protocol="tcp",
        port="80",
        action="deny",
    )
    assert AccessFlow.objects.count() == 2
    assert deny.action == "deny"


# 摘除与重建


@pytest.mark.django_db
def test_remove_device_context_keeps_other_devices_and_deletes_empty_rows():
    device_a, device_b = _device("_t_af_rm_a"), _device("_t_af_rm_b")
    shared = AccessFlow.objects.create(
        src_ip="10.0.0.1",
        src_prefix=32,
        dst_ip="10.0.0.2",
        dst_prefix=32,
        protocol="tcp",
        port="80",
        action="allow",
    )
    policy_a = AccessFlowPolicy.objects.create(device_id=device_a.pk, policy_pk=1, context={"device_id": device_a.pk, "policy_pk": 1})
    policy_b = AccessFlowPolicy.objects.create(device_id=device_b.pk, policy_pk=2, context={"device_id": device_b.pk, "policy_pk": 2})
    AccessFlowHit.objects.create(flow_key=shared, policy=policy_a)
    AccessFlowHit.objects.create(flow_key=shared, policy=policy_b)
    only_a = AccessFlow.objects.create(
        src_ip="192.0.2.1",
        src_prefix=32,
        dst_ip="192.0.2.2",
        dst_prefix=32,
        protocol="tcp",
        port="22",
        action="allow",
    )
    policy_a2 = AccessFlowPolicy.objects.create(device_id=device_a.pk, policy_pk=9, context={"device_id": device_a.pk, "policy_pk": 9})
    AccessFlowHit.objects.create(flow_key=only_a, policy=policy_a2)

    remove_device_context(device_a.pk)

    assert list(shared.hits.values_list("policy__device_id", "policy__policy_pk")) == [(device_b.pk, 2)], "B 设备的上下文要保留"
    assert not AccessFlowPolicy.objects.filter(device_id=device_a.pk).exists()
    assert AccessFlow.objects.filter(pk=only_a.pk).exists(), "flow 表只增不删，空流由查询过滤"


@pytest.mark.django_db
def test_remove_device_context_does_not_touch_other_device_ids():
    """设备 1 的摘除不能误伤设备 11"""
    device_1, device_11 = _device("_t_af_rm_1"), _device("_t_af_rm_11")
    row = AccessFlow.objects.create(
        src_ip="10.0.0.1",
        src_prefix=32,
        dst_ip="10.0.0.2",
        dst_prefix=32,
        protocol="tcp",
        port="80",
        action="allow",
    )
    policy_1 = AccessFlowPolicy.objects.create(device_id=device_1.pk, policy_pk=1, context={"device_id": device_1.pk, "policy_pk": 1})
    policy_11 = AccessFlowPolicy.objects.create(device_id=device_11.pk, policy_pk=2, context={"device_id": device_11.pk, "policy_pk": 2})
    AccessFlowHit.objects.create(flow_key=row, policy=policy_1)
    AccessFlowHit.objects.create(flow_key=row, policy=policy_11)

    remove_device_context(device_1.pk)

    assert list(row.hits.values_list("policy__device_id", flat=True)) == [device_11.pk]


@pytest.mark.django_db
def test_rebuild_device_drops_stale_flows_after_policy_change():
    """策略改了：重建后旧键的行消失、新键出现（先摘后写的整设备语义）"""
    device = _device("_t_af_stale")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    svc = _service(device, "http", protocol="tcp", port="80")
    _policy(device, "1", src=(src,), dst=(dst,), svc=(svc,))
    rebuild_device(device)
    assert AccessFlow.objects.count() == 1

    # 换一套地址（同策略 pk）
    policy = Policy.objects.get(device=device, policy_id="1")
    policy.source_addresses.set([_host(device, "172.16.0.1")])
    rebuild_device(device)

    rows = list(_device_rows(device))
    assert len(rows) == 1
    assert rows[0].src_ip == "172.16.0.1"
    assert rows[0].has_hit is True, "写入命中后 has_hit 标记为 True"


@pytest.mark.django_db
def test_rebuild_device_cleans_up_when_all_policies_removed():
    device = _device("_t_af_clean")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    _policy(device, "1", src=(src,), dst=(dst,))
    rebuild_device(device)
    assert AccessFlow.objects.count() == 1

    Policy.objects.filter(device=device).delete()
    created, updated = rebuild_device(device)

    assert _device_rows(device).count() == 0, "设备没有策略时重建清理命中与快照（流保留）"
    assert not AccessFlowPolicy.objects.filter(device_id=device.pk).exists()
    assert (created, updated) == (0, 0)


@pytest.mark.django_db
def test_rebuild_device_streams_batches_and_clears_stale(monkeypatch):
    """批量写库：即使每批 1 条流也能写入并切换签名，旧 hash 命中被清掉"""
    monkeypatch.setattr("analysis.policy_expand._write_batch_size", lambda: 1)
    device = _device("_t_af_sync_chunks")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    svc = _service(device, "http", protocol="tcp", port="80")
    policy = _policy(device, "1", src=(src,), dst=(dst,), svc=(svc,))
    rebuild_device(device)
    assert len(list(_device_rows(device))) == 1

    other = _host(device, "10.0.0.9")
    policy.source_addresses.set([other])
    rebuild_device(device)

    rows = list(_device_rows(device))
    assert len(rows) == 1
    assert rows[0].src_ip == "10.0.0.9"
    row = AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=policy.pk)
    assert row.signature
    assert set(AccessFlowHit.objects.filter(policy=row).values_list("flow_key__src_ip", flat=True)) == {"10.0.0.9"}


# rebuild_access_flows 管理命令


def _run_command(*args) -> str:
    out = StringIO()
    call_command("rebuild", "access-flows", *args, stdout=out)
    return out.getvalue()


@pytest.mark.django_db
def test_command_sync_rebuilds_in_process():
    device = _device("_t_af_cmd")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    svc = _service(device, "http", protocol="tcp", port="80")
    _policy(device, "1", src=(src,), dst=(dst,), svc=(svc,))

    output = _run_command("--device", device.hostname, "--sync")

    assert "sync" in output
    assert _device_rows(device).count() == 1


@pytest.mark.django_db
def test_command_dispatches_by_default(monkeypatch):
    device = _device("_t_af_cmd2")
    calls: list[int] = []
    monkeypatch.setattr("configs.trigger.request_rebuild", lambda device_id, hostname, force=False: calls.append(device_id))

    _run_command("--device", device.hostname)

    assert calls == [device.pk], "默认模式应逐台投递重建任务"


@pytest.mark.django_db
def test_command_dedupes_repeated_devices(monkeypatch):
    device = _device("_t_af_cmd3")
    calls: list[int] = []
    monkeypatch.setattr("configs.trigger.request_rebuild", lambda device_id, hostname, force=False: calls.append(device_id))

    _run_command("--device", device.hostname, "--device", device.hostname)

    assert calls == [device.pk], "同一台设备重复传入只投一次"


@pytest.mark.django_db
def test_command_force_passes_flag_to_dispatch(monkeypatch):
    """--force 通过任务参数透传（任务侧据此忽略签名未变化跳过）。"""
    device = _device("_t_af_cmd_force")
    calls: list[tuple[int, bool]] = []
    monkeypatch.setattr("configs.trigger.request_rebuild", lambda device_id, hostname, force=False: calls.append((device_id, force)))

    _run_command("--device", device.hostname, "--force")

    assert calls == [(device.pk, True)]


@pytest.mark.django_db
def test_command_unknown_device_raises():
    from django.core.management import CommandError

    with pytest.raises(CommandError, match="设备不存在"):
        _run_command("--device", "no-such-host")


@pytest.mark.django_db
def test_command_only_dispatches_firewall(monkeypatch):
    """访问流只来自防火墙策略：--device 传非防火墙跳过，--all 只投递防火墙。"""
    firewall = _device("_t_af_cmd_fw")
    switch = Device.objects.create(hostname="_t_af_cmd_sw", device_type="switch")
    calls: list[int] = []
    monkeypatch.setattr("configs.trigger.request_rebuild", lambda device_id, hostname, force=False: calls.append(device_id))

    output = _run_command("--device", switch.hostname)
    assert calls == []
    assert "非防火墙" in output

    _run_command("--all")
    assert calls == [firewall.pk], "--all 只处理防火墙设备"


# 服务拆行的端到端（真实模板 → 真实 Saver 顺序 → AccessFlow 两组合）


@pytest.mark.django_db
def test_multi_protocol_service_expands_into_two_flow_rows():
    """同名 service 两行（tcp 22 + udp 53）→ Service 两行、策略挂两行、
    AccessFlow 出 tcp/udp **两个组合**——修复前合并成一条 (tcp, "22,53")，
    udp/53 的流整条缺失（审计漏流）。

    走 build_saver_payloads 的真实执行顺序（registry 已保证 ServiceSaver 先于
    PolicySaver——先有稳定行、再挂 M2M）。
    """
    from configs.parsers.factory import ParserFactory
    from configs.savers.registry import build_saver_payloads

    device = _device("_t_svc_flow")
    parsed = ParserFactory.get_parser_by_keys("Hillstone", "firewall").parse(
        'service "X-wrapper"\n  tcp dst 22\n  udp dst 53\nexit\nrule id 1\n  action permit\n  src-ip 10.0.0.1\n  dst-ip 10.0.0.2\n  service "X-wrapper"\n  name "r1"\nexit\n'
    )
    assert parsed.get("services"), "样例应解析出 services（真实模板路径）"

    payloads = build_saver_payloads("firewall", parsed)
    # 排序保证：被引用的维表（ServiceSaver）必须排在引用方（PolicySaver）之前
    saver_names = [type(saver).__name__ for saver, _ in payloads]
    assert saver_names[0] == "ServiceSaver", f"ServiceSaver 应先跑，实际顺序 {saver_names}"
    for saver, payload in payloads:
        saver.save(device, payload)

    # 1) Service 拆两行
    svc_rows = {(s.protocol, s.port) for s in Service.objects.filter(device=device, name="X-wrapper")}
    assert svc_rows == {("tcp", "22"), ("udp", "53")}

    # 2) 策略挂上全部两行（引用名字 = 挂它的全部端口定义）
    policy = Policy.objects.get(device=device)
    assert policy.services.count() == 2

    # 3) AccessFlow 展开 tcp/udp 两个组合（下游漏流修复的最终证据）
    rebuild_device(device)
    flows = {(row.protocol, row.port) for row in _device_rows(device)}
    assert flows == {("tcp", "22"), ("udp", "53")}


@pytest.mark.django_db
def test_policy_reference_gets_all_rows_even_when_defined_first():
    """Service 先于 Policy 跑（registry 排序）时，引用拿到的是全部行——
    补充场景：占位逻辑不应发生（真行已存在 → missing 为空 → 无 any 占位混入）"""
    from configs.savers.registry import build_saver_payloads

    device = _device("_t_svc_noplace")
    parsed = {
        "services": {"DUAL": [{"protocol": "tcp", "port": "80"}, {"protocol": "udp", "port": "80"}]},
        "policies": {
            "policy_id": "1",
            "action": "allow",
            "service": ["DUAL"],
            "src-ip": ["10.0.0.1"],
            "dst-ip": ["10.0.0.2"],
            "name": "r1",
        },
    }
    for saver, payload in build_saver_payloads("firewall", parsed):
        saver.save(device, payload)

    assert Service.objects.filter(device=device, name="DUAL").count() == 2
    assert not Service.objects.filter(device=device, name="DUAL", protocol="any").exists(), "真行已存在时不该再建 any 占位——占位混入会让 AccessFlow 多出一个 any 组合"
    policy = Policy.objects.get(device=device)
    assert policy.services.count() == 2


# action 进键：同五元组按动作分行
@pytest.mark.django_db
def test_same_five_tuple_allow_and_deny_land_as_two_rows():
    """真实展开路径：同五元组被 allow 与 deny 策略命中 → 两行、action 各一

    contexts 不混：allow 行只挂 allow 策略的 context（行级 action 恒等于其
    contexts 内各 context 的 action）。
    """
    device = _device("_t_af_action")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    svc = _service(device, "http", protocol="tcp", port="80")
    allow_policy = _policy(device, "1", src=(src,), dst=(dst,), svc=(svc,), order=0)
    deny_policy = _policy(device, "2", src=(src,), dst=(dst,), svc=(svc,), order=1)
    deny_policy.action = "deny"
    deny_policy.save(update_fields=["action"])

    rebuild_device(device)

    rows = list(_device_rows(device))
    assert len(rows) == 2, f"allow/deny 必须分行，实际 {len(rows)} 行"
    assert {row.action for row in rows} == {"allow", "deny"}
    # 各行只挂自己动作的 context
    by_action = {row.action: row for row in rows}
    assert set(by_action["allow"].hits.values_list("policy__policy_pk", flat=True)) == {allow_policy.pk}
    assert set(by_action["deny"].hits.values_list("policy__policy_pk", flat=True)) == {deny_policy.pk}
    # 行级 action 恒等于 context 的 action
    for row in rows:
        assert all(hit.policy.context["action"] == row.action for hit in row.hits.select_related("policy"))


@pytest.mark.django_db
def test_upsert_separates_actions_into_two_rows():
    """直接喂 upsert：同前段键、不同 action 的两条 flow → 两行（键含 action 的直接证据）"""
    base = ("10.0.0.1", 32, "", "10.0.0.2", 32, "", "tcp", "80", "", "")
    device = _device("_t_af_up_action")
    context = {
        "device_id": device.pk,
        "hostname": device.hostname,
        "policy_pk": 1,
        "policy_id": "1",
        "name": "p",
        "action": "allow",
        "order": 0,
        "enabled": True,
    }
    flows = [
        {"key": (*base, "allow"), "contexts": {f"{device.pk}:1": dict(context, action="allow")}},
        {"key": (*base, "deny"), "contexts": {f"{device.pk}:2": dict(context, policy_pk=2, action="deny")}},
    ]

    assert upsert_flows(flows) == (2, 0)
    assert AccessFlow.objects.count() == 2


@pytest.mark.django_db
def test_placeholder_service_keyed_by_name_not_any():
    """占位服务以服务名作为解析依据单独成键：同一条 (源, 目的, 动作) 下，
    「占位 http」与「真正的 any」是两行——把占位算成 any 会放大审计口径"""
    device = _device("_t_af_ph")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    real_any = _service(device, "real-any", protocol="any")
    # 占位行：策略引用了、但配置里没有定义段（PolicySaver 占位的形状）
    builtin = Service.objects.create(device=device, name="HTTP", protocol="any", placeholder=True)

    _policy(device, "1", src=(src,), dst=(dst,), svc=(real_any,))
    _policy(device, "2", src=(src,), dst=(dst,), svc=(builtin,), order=1)
    rebuild_device(device)

    rows = list(AccessFlow.objects.all())
    assert len(rows) == 2, "占位 http 与真 any 各自成行，不能混聚"
    by_name = {row.service_name: row for row in rows}
    assert set(by_name) == {"", "http"}
    assert by_name[""].protocol == "any"
    assert by_name["http"].protocol == "any", "占位行协议位是「解析不出协议端口」的忠实表达"


@pytest.mark.django_db
def test_apply_policy_skips_when_target_is_stale():
    """目标签名不等于 configs 当前签名：放弃切换并清理本次新版本命中。"""
    from analysis.policy_expand import apply_policy
    from configs.signature import sync_policy_signatures

    device = _device("_t_af_stale_target")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    policy = _policy(device, "1", src=(src,), dst=(dst,))
    sync_policy_signatures(device)
    loaded = device_policies_get(device, policy.pk)
    stale_target = "f" * 32
    result = apply_policy(device, loaded, stale_target, check_current=True)

    assert result.applied is False
    assert not AccessFlowHit.objects.filter(policy__device_id=device.pk).exists()
    assert not AccessFlowPolicy.objects.filter(device_id=device.pk, signature=stale_target).exists()


@pytest.mark.django_db
def test_sync_policy_signatures_drops_removed_policy():
    """删除策略后同步签名：ConfigSignature 对应行被清掉。"""
    from configs.models import ConfigSignature
    from configs.signature import sync_policy_signatures

    device = _device("_t_af_sig_drop")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    policy = _policy(device, "1", src=(src,), dst=(dst,))
    sync_policy_signatures(device)
    assert ConfigSignature.objects.filter(device=device, kind="policy").count() == 1

    policy.delete()
    sync_policy_signatures(device)
    assert ConfigSignature.objects.filter(device=device, kind="policy").count() == 0


def device_policies_get(device, pk):
    from configs.signature import device_policies

    return device_policies(device).get(pk=pk)


# 域名（仅目的侧）


@pytest.mark.django_db
def test_domain_destination_flows_into_key_and_normalizes():
    """目的域名归一后进 dst_ip、前缀固定 0；通配符与精确域名是不同键。"""
    device = _device("_t_af_domain")
    src = _host(device, "10.0.0.1")
    wildcard = _domain(device, "*.Example.COM.")
    exact = _domain(device, "www.example.com")
    svc = _service(device, "web", protocol="tcp", port="443")
    _policy(device, "1", src=(src,), dst=(wildcard, exact), svc=(svc,))
    rebuild_device(device)

    keys = {_key(row) for row in _device_rows(device)}
    assert ("10.0.0.1", 32, "", "*.example.com", 0, "", "tcp", "443", "", "", "allow") in keys
    assert ("10.0.0.1", 32, "", "www.example.com", 0, "", "tcp", "443", "", "", "allow") in keys


@pytest.mark.django_db
def test_domain_source_is_rejected_and_does_not_amplify_to_any():
    """源侧不支持域名：全是域名的策略不展开（不回退 any）；混合时只保留 IP 成员。"""
    device = _device("_t_af_src_domain")
    src_domain = _domain(device, "example.com")
    src_ip = _host(device, "10.0.0.1")
    dst = _host(device, "10.0.0.2")
    _policy(device, "1", src=(src_domain,), dst=(dst,))
    _policy(device, "2", src=(src_ip, src_domain), dst=(dst,), order=1)
    rebuild_device(device)

    rows = list(_device_rows(device))
    assert rows, "混合源的策略仍应展开出 IP 流"
    assert {row.src_ip for row in rows} == {"10.0.0.1"}
    assert all(row.src_ip != "0.0.0.0" for row in rows), "含域名的源组不能放大成任意"


@pytest.mark.django_db
def test_address_book_hash_tracks_domain_members():
    """域名成员进地址组 hash；归一后同域名的不同写法 hash 相同。"""
    from configs.signature import address_book_hash

    device = _device("_t_af_domain_hash")
    upper = _domain(device, "*.Example.com")
    lower = _domain(device, "*.example.com")
    assert address_book_hash(upper) == address_book_hash(lower)
    changed = _domain(device, "example.com")
    assert address_book_hash(upper) != address_book_hash(changed)


# 跨策略分片写库


@pytest.mark.django_db(transaction=True)
def test_apply_policies_shards_across_policies_and_threads():
    """多个策略的流合并成固定大小分片写入（多片 + 线程池），签名/命中/标记都落库。"""
    from analysis.policy_expand import apply_policies
    from configs.signature import device_policies, policy_hash

    device = _device("_t_af_shard_multi")
    policies = []
    for index in range(3):
        src = _host(device, f"10.0.{index}.1")
        dsts = tuple(_host(device, f"10.0.{index}.{suffix}") for suffix in range(2, 6))
        svc = _service(device, f"http-{index}", protocol="tcp", port="80")
        policies.append(_policy(device, str(index), src=(src,), dst=dsts, svc=(svc,), order=index))
    loaded = list(device_policies(device).filter(pk__in=[policy.pk for policy in policies]))
    targets = {policy.pk: policy_hash(policy) for policy in loaded}

    result = apply_policies(device, loaded, targets, check_current=False, batch_size=2, threads=2)

    assert result.flows == 12
    assert result.hits == 12
    assert result.switched == 3
    assert AccessFlow.objects.filter(has_hit=True).count() == 12
    assert {row.policy_pk: row.signature for row in AccessFlowPolicy.objects.filter(device_id=device.pk)} == targets
    assert AccessFlowHit.objects.filter(policy__device_id=device.pk).count() == 12


@pytest.mark.django_db
def test_apply_policies_switches_valid_and_drops_stale():
    """同一批里过期目标不切换并清掉新命中；有效策略照常切换并标记 has_hit。"""
    from analysis.policy_expand import apply_policies
    from configs.signature import device_policies, sync_policy_signatures

    device = _device("_t_af_shard_stale")
    valid = _policy(device, "1", src=(_host(device, "10.0.0.1"),), dst=(_host(device, "10.0.0.2"),))
    stale = _policy(device, "2", src=(_host(device, "10.0.0.3"),), dst=(_host(device, "10.0.0.4"),), order=1)
    signatures = sync_policy_signatures(device)
    loaded = {policy.pk: policy for policy in device_policies(device).filter(pk__in=[valid.pk, stale.pk])}
    stale_target = "f" * 32

    result = apply_policies(
        device,
        [loaded[valid.pk], loaded[stale.pk]],
        {valid.pk: signatures[valid.pk], stale.pk: stale_target},
        threads=1,
    )

    assert result.switched == 1
    assert result.stale == 1
    assert AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=valid.pk).signature == signatures[valid.pk]
    stale_row = AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=stale.pk)
    assert stale_row.signature == ""
    assert not AccessFlowHit.objects.filter(policy=stale_row).exists()
    assert AccessFlow.objects.get(src_ip="10.0.0.1").has_hit is True
    assert not AccessFlow.objects.filter(src_ip="10.0.0.3").exists(), "过期策略不写流也不写命中"


@pytest.mark.django_db
def test_apply_policies_reapply_cleans_old_hits():
    """策略内容变化后重跑：旧命中清掉、空流 has_hit 回落、新流标记为有命中。"""
    from analysis.policy_expand import apply_policies
    from configs.signature import device_policies, policy_hash

    device = _device("_t_af_shard_reapply")
    src = _host(device, "10.0.0.1")
    dst = _host(device, "10.0.0.2")
    policy = _policy(device, "1", src=(src,), dst=(dst,))
    loaded = device_policies(device).get(pk=policy.pk)
    first_sig = policy_hash(loaded)
    apply_policies(device, [loaded], {policy.pk: first_sig}, check_current=False, threads=1)
    assert AccessFlowHit.objects.filter(policy__device_id=device.pk).count() == 1

    policy.source_addresses.set([_host(device, "10.0.0.9")])
    loaded = device_policies(device).get(pk=policy.pk)
    second_sig = policy_hash(loaded)
    assert second_sig != first_sig
    result = apply_policies(device, [loaded], {policy.pk: second_sig}, check_current=False, threads=1)

    assert result.switched == 1
    assert result.deleted_hits == 1
    assert AccessFlowHit.objects.filter(policy__device_id=device.pk).count() == 1
    assert set(AccessFlowHit.objects.filter(policy__device_id=device.pk).values_list("flow_key__src_ip", flat=True)) == {"10.0.0.9"}
    old_flow = AccessFlow.objects.get(src_ip="10.0.0.1")
    assert old_flow.has_hit is False
    assert AccessFlow.objects.get(src_ip="10.0.0.9").has_hit is True


@pytest.mark.django_db
def test_reapply_same_signature_rewrites_hits():
    """签名未变时重新应用：先删本组旧命中再按展开重写，多余命中随之清掉。"""
    from analysis.policy_expand import apply_policies
    from configs.signature import device_policies, policy_hash

    device = _device("_t_af_force_diff")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    policy = _policy(device, "1", src=(src,), dst=(dst,))
    loaded = device_policies(device).get(pk=policy.pk)
    sig = policy_hash(loaded)
    apply_policies(device, [loaded], {policy.pk: sig}, check_current=False, threads=1)
    row = AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=policy.pk)
    flow = AccessFlow.objects.get(src_ip="10.0.0.1")
    AccessFlowHit.objects.filter(policy=row).delete()

    other = AccessFlow.objects.create(src_ip="10.9.9.9", src_prefix=32, dst_ip="10.0.0.2", dst_prefix=32, protocol="tcp", action="allow")
    AccessFlowHit.objects.create(flow_key=other, policy=row)
    AccessFlow.objects.filter(pk=other.pk).update(has_hit=True)

    result = apply_policies(device, [loaded], {policy.pk: sig}, check_current=False, threads=1)

    assert result.flows == 1
    assert result.hits == 1, "只补回缺失的那条命中"
    assert result.deleted_hits == 1, "只删多余的那条命中"
    assert set(AccessFlowHit.objects.filter(policy=row).values_list("flow_key_id", flat=True)) == {flow.key_hash}
    flow.refresh_from_db()
    other.refresh_from_db()
    assert flow.has_hit is True
    assert other.has_hit is False


@pytest.mark.django_db
def test_reapply_unchanged_writes_no_hits():
    """展开结果与旧命中完全一致（强制重建未变）：不删不插，命中表零写入。"""
    from analysis.policy_expand import apply_policies
    from configs.signature import device_policies, policy_hash

    device = _device("_t_af_diff_noop")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    policy = _policy(device, "1", src=(src,), dst=(dst,))
    loaded = device_policies(device).get(pk=policy.pk)
    sig = policy_hash(loaded)
    first = apply_policies(device, [loaded], {policy.pk: sig}, check_current=False, threads=1)
    assert first.hits == 1

    second = apply_policies(device, [loaded], {policy.pk: sig}, check_current=False, threads=1)

    assert second.hits == 0, "旧命中与新展开一致，不重复插"
    assert second.deleted_hits == 0, "没有多余命中可删"
    assert second.switched == 1
    assert AccessFlowHit.objects.filter(policy__device_id=device.pk).count() == 1


@pytest.mark.django_db
def test_hits_fingerprint_matches_python_crc():
    """MySQL 侧的 COUNT + SUM(CRC32(CONCAT(flow_key, ':', policy_id))) 与 Python 侧同口径。"""
    import zlib

    from analysis.policy_expand import _hits_fingerprint

    device = _device("_t_af_fingerprint")
    src, dst = _host(device, "10.0.0.1"), _host(device, "10.0.0.2")
    policy = _policy(device, "1", src=(src,), dst=(dst,))
    rebuild_device(device)
    row = AccessFlowPolicy.objects.get(device_id=device.pk, policy_pk=policy.pk)
    hit = AccessFlowHit.objects.get(policy=row)
    expected = zlib.crc32(f"{hit.flow_key_id}:{row.pk}".encode("ascii")) & 0xFFFFFFFF

    count, checksum = _hits_fingerprint([row.pk])

    assert count == 1
    assert checksum == expected
