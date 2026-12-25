"""访问流的 Stream 通道（analysis.access_stream）：编解码、单写者入库、ACK 语义。

不碰真实 Redis：消息体用生产者的真实路径（collect → encode）构造，处理侧直接调
``handle_message``；消费者命令的 ACK 行为用假 client 验证（成功才 ack、失败留 PEL）。
"""

import inspect

import pytest
import redis

from analysis.access_stream import (
    ChunkWaitingError,
    batch_key,
    decode_batch,
    decode_message,
    encode_chunks,
    encode_message,
    handle_message,
    publish,
    signature_key,
)
from analysis.management.commands.access_flow_consumer import Command as ConsumerCommand
from analysis.policy_expand import collect_device_flows
from assets.models import Device
from configs.models import AddressBook, Policy, Service
from core.config import SETTING_DEFAULTS


def _device(hostname: str) -> Device:
    return Device.objects.create(hostname=hostname, device_type="firewall")


def _seed_policy(device: Device, pid: str = "1") -> Policy:
    src = AddressBook.objects.create(device=device, name="s", address_type="host", ip_address="10.0.0.1")
    dst = AddressBook.objects.create(device=device, name="d", address_type="host", ip_address="10.0.0.2")
    service = Service.objects.create(device=device, name="web", protocol="tcp", port="80")
    policy = Policy.objects.create(device=device, policy_id=pid, order=0, name=f"p-{pid}")
    policy.source_addresses.set([src])
    policy.destination_addresses.set([dst])
    policy.services.set([service])
    return policy


def _message(device: Device) -> dict[str, str]:
    """走生产者的真实路径造一条消息（collect → encode）"""
    return encode_message(device, collect_device_flows(device))


# 编解码


@pytest.mark.django_db
def test_encode_decode_roundtrip_preserves_keys_and_contexts():
    device = _device("_t_as_rt")
    policy = _seed_policy(device)

    fields = _message(device)
    device_id, flows = decode_message(fields)

    assert device_id == device.pk
    assert len(flows) == 1
    flow = flows[0]
    assert flow["key"] == ("10.0.0.1", 32, "", "10.0.0.2", 32, "", "tcp", "80", "", "", "allow")
    context = flow["contexts"][f"{device.pk}:{policy.pk}"]
    assert context["device_id"] == device.pk
    assert context["hostname"] == device.hostname
    assert context["policy_id"] == "1"


@pytest.mark.django_db
def test_encode_decode_roundtrip_preserves_signatures_and_delta():
    device = _device("_t_as_sig_rt")
    _seed_policy(device)
    fields = encode_message(
        device,
        collect_device_flows(device),
        signatures='{"1":"abc"}',
        mode="delta",
        delta={"changed": [1], "removed": [2]},
    )
    batch = decode_batch(fields)
    assert batch.signatures == '{"1":"abc"}'
    assert batch.mode == "delta"
    assert batch.changed_pks == [1]
    assert batch.removed_pks == [2]


@pytest.mark.django_db
def test_handle_message_records_signature_after_success():
    device = _device("_t_as_sig_rec")
    _seed_policy(device)
    client = _FakeClient()
    fields = encode_message(device, collect_device_flows(device), signatures='{"1":"abc"}')
    handle_message(fields, client=client)
    assert client.kv[signature_key(device.pk)] == '{"1":"abc"}'


@pytest.mark.django_db
def test_multi_chunk_writes_signature_only_on_last(monkeypatch):
    monkeypatch.setattr("analysis.access_stream._chunk_rows", lambda: 1)
    monkeypatch.setattr("analysis.access_stream._chunk_bytes", lambda: 1024 * 1024)
    device = _device("_t_as_sig_multi")
    policy = _seed_policy(device)
    extra = AddressBook.objects.create(device=device, name="s2", address_type="host", ip_address="10.0.0.9")
    policy.source_addresses.add(extra)
    flows = collect_device_flows(device)
    chunks = [fields for fields, _count in encode_chunks(device, flows, batch_id="500", signatures='{"1":"sig"}')]
    client = _FakeClient()

    handle_message(chunks[0], client=client)
    assert signature_key(device.pk) not in client.kv, "首片成功还不能标记整机签名"
    handle_message(chunks[1], client=client)
    assert client.kv[signature_key(device.pk)] == '{"1":"sig"}'


@pytest.mark.django_db
def test_delta_message_replaces_only_changed_policy():
    import json

    from analysis.models import AccessFlow
    from analysis.policy_expand import iter_selected_flows

    device = _device("_t_as_delta")
    policy = _seed_policy(device)
    handle_message(_message(device))

    new_src = AddressBook.objects.create(device=device, name="s2", address_type="host", ip_address="10.0.0.9")
    policy.source_addresses.set([new_src])
    flows = list(iter_selected_flows(device, [policy.pk]))
    signatures = json.dumps({str(policy.pk): "new"})
    fields = encode_message(
        device,
        flows,
        batch_id="700",
        mode="delta",
        delta={"changed": [policy.pk], "removed": []},
        signatures=signatures,
    )
    client = _FakeClient()
    handle_message(fields, client=client)

    assert list(AccessFlow.objects.filter(hits__policy__device_id=device.pk).values_list("src_ip", flat=True)) == ["10.0.0.9"]
    assert not AccessFlow.objects.filter(src_ip="10.0.0.1").exists()
    assert client.kv[signature_key(device.pk)] == signatures


def test_decode_legacy_nine_tuple_key_pads_action():
    """升级前的旧 wire 消息是九元组（无 action 一位）：decode 补 allow 并插 service_name——

    不补位的话消费侧 upsert 的 key[10] 直接 IndexError 崩掉 consumer；
    deny 混行由下一次 rebuild 的 sync_device 拆正。
    """
    import json

    legacy_key = ["10.0.0.1", 32, "", "10.0.0.2", 32, "", "tcp", "80", ""]
    fields = {
        "device_id": "7",
        "hostname": "legacy-host",
        "flows": json.dumps([[legacy_key, []]]),
    }

    device_id, flows = decode_message(fields)

    assert device_id == 7
    assert flows[0]["key"] == (*legacy_key, "", "allow")
    assert len(flows[0]["key"]) == 11


@pytest.mark.django_db
def test_decode_missing_field_raises():
    device = _device("_t_as_bad")
    fields = _message(device)
    del fields["flows"]
    with pytest.raises(ValueError, match="缺少字段"):
        decode_message(fields)


# 单写者入库语义


@pytest.mark.django_db
def test_handle_message_is_idempotent():
    device = _device("_t_as_idem")
    _seed_policy(device)
    fields = _message(device)

    first = handle_message(fields)
    second = handle_message(fields)

    from analysis.models import AccessFlow

    assert AccessFlow.objects.count() == 1, "重放不该多出行"
    assert first[0] == 1 and second == (0, 0)


@pytest.mark.django_db
def test_handle_message_replaces_only_its_own_device():
    """消息 A = 设备 A 的完整状态：替换成它不会动设备 B 的上下文，也不删 B 的行"""
    from analysis.models import AccessFlow

    device_a, device_b = _device("_t_as_a"), _device("_t_as_b")
    _seed_policy(device_a, "1")
    # B 设备一条**不同键**的流，先入库
    service_b = Service.objects.create(device=device_b, name="ssh", protocol="tcp", port="22")
    src_b = AddressBook.objects.create(device=device_b, name="sb", address_type="host", ip_address="192.0.2.1")
    dst_b = AddressBook.objects.create(device=device_b, name="db", address_type="host", ip_address="192.0.2.2")
    policy_b = Policy.objects.create(device=device_b, policy_id="1", order=0, name="p1")
    policy_b.source_addresses.set([src_b])
    policy_b.destination_addresses.set([dst_b])
    policy_b.services.set([service_b])
    handle_message(_message(device_b))

    # A 的消息（空状态：删光 A 的策略）重放，不该影响 B
    Policy.objects.filter(device=device_a).delete()
    handle_message(_message(device_a))

    remaining = list(AccessFlow.objects.all())
    assert len(remaining) == 1
    assert list(remaining[0].hits.values_list("policy__device_id", flat=True)) == [device_b.pk]


@pytest.mark.django_db
def test_handle_message_clears_device_when_no_policies_left():
    from analysis.models import AccessFlow

    device = _device("_t_as_clear")
    _seed_policy(device)
    handle_message(_message(device))
    assert AccessFlow.objects.count() == 1

    Policy.objects.filter(device=device).delete()
    handle_message(_message(device))

    assert AccessFlow.objects.count() == 0, "空消息 = 清掉该设备的全部残留上下文"


# 消费者命令的 ACK 语义


class _FakeClient:
    def __init__(self):
        self.acked: list[str] = []
        self.deleted: list[str] = []
        self.deliveries: dict[str, int] = {}
        self.kv: dict[str, str] = {}
        self.xadded: list[dict] = []

    def xack(self, stream: str, group: str, message_id: str) -> None:
        self.acked.append(message_id)

    def xdel(self, stream: str, *message_ids: str) -> None:
        self.deleted.extend(message_ids)

    def get(self, key):
        return self.kv.get(str(key))

    def set(self, key, value, ex=None):
        self.kv[str(key)] = value

    def delete(self, *keys):
        for key in keys:
            self.kv.pop(str(key), None)

    def exists(self, key):
        return 1 if str(key) in self.kv else 0

    def xadd(self, stream, fields, maxlen=None, approximate=True):
        self.xadded.append(fields)
        return f"{len(self.xadded)}-0"

    # 与 redis-py 真签名同形（count 必填），漏传参数会在测试里直接 TypeError
    def xpending_range(self, name, groupname, min, max, count, consumername=None, idle=None):
        if min in self.deliveries:
            return [{"message_id": min, "times_delivered": self.deliveries[min]}]
        return []


@pytest.mark.django_db
def test_consumer_acks_after_successful_handle(monkeypatch):
    monkeypatch.setattr("analysis.access_stream.handle_message", lambda fields, client=None: (1, 2))
    client = _FakeClient()

    ConsumerCommand()._process(client, "100-0", {"flows": b"[]"})

    assert client.acked == ["100-0"], "入库成功才 ack"


@pytest.mark.django_db
def test_consumer_keeps_message_on_failure(monkeypatch):
    """处理失败不 ack：消息留在 PEL 等 XAUTOCLAIM 重投（幂等重放不脏数据）"""

    def _boom(fields, client=None):
        raise RuntimeError("db down")

    monkeypatch.setattr("analysis.access_stream.handle_message", _boom)
    client = _FakeClient()

    ConsumerCommand()._process(client, "100-0", {"flows": b"[]"})

    assert client.acked == []


@pytest.mark.django_db
def test_consumer_dead_letters_at_threshold_before_processing(monkeypatch):
    """已投递 ≥ 阈值的毒消息在处理前判死：XACK + XDEL，不碰载荷。"""
    handled: list = []
    monkeypatch.setattr("analysis.access_stream.handle_message", lambda fields, client=None: handled.append(fields) or (1, 0))
    client = _FakeClient()
    client.deliveries["100-0"] = SETTING_DEFAULTS["ACCESS_FLOW_MAX_DELIVERIES"]

    ConsumerCommand()._process(client, "100-0", {"flows": b"[]", "hostname": b"fw-1", "device_id": b"7"})

    assert handled == [], "判死的消息不应被处理"
    assert client.acked == ["100-0"], "XACK 出 PEL，停止重投"
    assert client.deleted == ["100-0"], "XDEL 释放 redis 里的大载荷"


@pytest.mark.django_db
def test_consumer_processes_below_dead_letter_threshold(monkeypatch):
    """阈值以下照常处理：判死只针对反复失败的毒消息，不误伤正常重投。"""
    monkeypatch.setattr("analysis.access_stream.handle_message", lambda fields, client=None: (1, 0))
    client = _FakeClient()
    client.deliveries["100-0"] = SETTING_DEFAULTS["ACCESS_FLOW_MAX_DELIVERIES"] - 1

    ConsumerCommand()._process(client, "100-0", {"flows": b"[]"})

    assert client.acked == ["100-0"]
    assert client.deleted == []


@pytest.mark.django_db
def test_consumer_fails_open_when_pending_lookup_fails(monkeypatch):
    """XPENDING 查询失败按首次投递处理：宁可多试一次，也不能把正常消息误判死。"""

    class _BrokenPending(_FakeClient):
        def xpending_range(self, *args, **kwargs):
            raise RuntimeError("redis hiccup")

    monkeypatch.setattr("analysis.access_stream.handle_message", lambda fields, client=None: (1, 0))
    client = _BrokenPending()

    ConsumerCommand()._process(client, "100-0", {"flows": b"[]"})

    assert client.acked == ["100-0"]
    assert client.deleted == []


def test_consumer_count_default_bounds_fetch_memory():
    """--count 是单轮内存上界：一条消息最坏几十 MB，调大前先想内存。"""
    parser = ConsumerCommand().create_parser("manage.py", "access_flow_consumer")
    assert parser.parse_args([]).count == 10


def test_fake_pending_signature_matches_redis_py():
    """假 client 的 xpending_range 必须与 redis-py 同形，漏传 count 才能在测试里暴露。"""

    def shape(fn):
        return [(p.name, p.default is inspect.Parameter.empty) for p in inspect.signature(fn).parameters.values()]

    assert shape(_FakeClient.xpending_range) == shape(redis.Redis.xpending_range)


def test_consumer_startup_message_uses_command_output(monkeypatch):
    """启动/退出是给操作者看的：必须走 self.stdout，不能依赖 LOGGING 配置/级别。

    手动执行 manage.py access_flow_consumer 时终端要能立刻看到这两行；若改成
    logger.info，DJANGO_LOG_LEVEL=WARNING 或日志配置被接管时就静默了，且
    call_command(stdout=...) 也捕获不到。
    """
    import io
    import signal

    from django.core.management import call_command

    class _IdleClient:
        def xreadgroup(self, *args, **kwargs):
            return None

        def xautoclaim(self, *args, **kwargs):
            return (b"0-0", [])

    monkeypatch.setattr("analysis.access_stream.get_redis", lambda: _IdleClient())
    monkeypatch.setattr("analysis.access_stream.ensure_group", lambda client: None)
    monkeypatch.setattr("analysis.access_stream.beat", lambda client=None: None)
    monkeypatch.setattr("analysis.access_stream.consumer_name", lambda: "test:1")

    out = io.StringIO()
    prev = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
    try:
        call_command("access_flow_consumer", once=True, stdout=out, stderr=io.StringIO(), skip_checks=True)
    finally:
        signal.signal(signal.SIGTERM, prev[0])
        signal.signal(signal.SIGINT, prev[1])

    assert "访问流消费启动" in out.getvalue()
    assert "访问流消费已退出" in out.getvalue()


# 分片投递与多片写库


@pytest.mark.django_db
def test_encode_chunks_splits_and_keeps_policy_context_per_chunk(monkeypatch):
    device = _device("_t_as_chunks")
    policy = _seed_policy(device)
    extra = AddressBook.objects.create(device=device, name="s2", address_type="host", ip_address="10.0.0.9")
    policy.source_addresses.add(extra)
    flows = collect_device_flows(device)
    assert len(flows) == 2

    monkeypatch.setattr("analysis.access_stream._chunk_rows", lambda: 1)
    monkeypatch.setattr("analysis.access_stream._chunk_bytes", lambda: 1024 * 1024)
    chunks = list(encode_chunks(device, flows, batch_id="100"))

    assert len(chunks) == 2
    seqs = []
    total = 0
    for fields, count in chunks:
        batch = decode_batch(fields)
        seqs.append(batch.seq)
        total += count
        assert batch.batch_id == "100"
        assert batch.device_id == device.pk
        assert len(batch.flows) == 1
        context = batch.flows[0]["contexts"][f"{device.pk}:{policy.pk}"]
        assert context["device_id"] == device.pk
        assert context["hostname"] == device.hostname
    assert seqs == [0, 1]
    assert total == 2
    assert chunks[0][0]["last"] == "0" and chunks[1][0]["last"] == "1"


@pytest.mark.django_db
def test_publish_registers_latest_batch_and_xadds_each_chunk(monkeypatch):
    device = _device("_t_as_pub")
    policy = _seed_policy(device)
    extra = AddressBook.objects.create(device=device, name="s2", address_type="host", ip_address="10.0.0.9")
    policy.source_addresses.add(extra)
    flows = collect_device_flows(device)

    monkeypatch.setattr("analysis.access_stream._chunk_rows", lambda: 1)
    monkeypatch.setattr("analysis.access_stream._chunk_bytes", lambda: 1024 * 1024)
    client = _FakeClient()

    assert publish(device, flows, client=client) == 2
    assert len(client.xadded) == 2
    assert client.kv[batch_key(device.pk)] == client.xadded[0]["batch_id"]
    assert {fields["seq"] for fields in client.xadded} == {"0", "1"}


@pytest.mark.django_db
def test_multi_chunk_reset_waits_for_first_chunk_and_skips_stale_batch(monkeypatch):
    from analysis.models import AccessFlow, AccessFlowHit

    monkeypatch.setattr("analysis.access_stream._chunk_rows", lambda: 1)
    monkeypatch.setattr("analysis.access_stream._chunk_bytes", lambda: 1024 * 1024)
    device = _device("_t_as_multi")
    policy = _seed_policy(device)
    old_flows = collect_device_flows(device)
    handle_message(encode_message(device, old_flows))
    assert AccessFlowHit.objects.filter(policy__device_id=device.pk).count() == 1

    extra = AddressBook.objects.create(device=device, name="s2", address_type="host", ip_address="10.0.0.9")
    policy.source_addresses.set([AddressBook.objects.get(device=device, name="s")])
    policy.source_addresses.add(extra)
    new_flows = collect_device_flows(device)
    assert len(new_flows) == 2

    chunks = [fields for fields, _count in encode_chunks(device, new_flows, batch_id="200")]
    client = _FakeClient()

    with pytest.raises(ChunkWaitingError):
        handle_message(chunks[1], client=client)

    handle_message(chunks[0], client=client)
    handle_message(chunks[1], client=client)

    keys = {(row.src_ip, row.port) for row in AccessFlow.objects.filter(hits__policy__device_id=device.pk).distinct()}
    assert keys == {("10.0.0.1", "80"), ("10.0.0.9", "80")}
    assert AccessFlowHit.objects.filter(policy__device_id=device.pk).count() == 2

    client.kv[batch_key(device.pk)] = "999"
    before = set(AccessFlow.objects.values_list("pk", flat=True))
    assert handle_message(chunks[0], client=client) == (0, 0)
    assert set(AccessFlow.objects.values_list("pk", flat=True)) == before


@pytest.mark.django_db
def test_multi_chunk_keeps_old_flows_until_last_chunk_and_prunes_then(monkeypatch):
    """方案 1：首片保留旧流（不立即清理），末片写入后再删本轮未再命中的旧流。"""
    from analysis.access_stream import orphans_key
    from analysis.models import AccessFlow, AccessFlowHit

    monkeypatch.setattr("analysis.access_stream._chunk_rows", lambda: 1)
    monkeypatch.setattr("analysis.access_stream._chunk_bytes", lambda: 1024 * 1024)
    device = _device("_t_as_keep_old")
    _seed_policy(device, "1")
    handle_message(_message(device))
    old_flow_id = AccessFlow.objects.get(src_ip="10.0.0.1").pk

    policy = Policy.objects.get(device=device, policy_id="1")
    policy.source_addresses.set(
        [
            AddressBook.objects.create(device=device, name="s2", address_type="host", ip_address="10.0.0.8"),
            AddressBook.objects.create(device=device, name="s3", address_type="host", ip_address="10.0.0.9"),
        ]
    )
    flows = collect_device_flows(device)
    assert len(flows) == 2
    chunks = [fields for fields, _count in encode_chunks(device, flows, batch_id="300")]
    client = _FakeClient()

    handle_message(chunks[0], client=client)
    assert AccessFlow.objects.filter(pk=old_flow_id).exists(), "首片后旧流保留（候选还没清理）"
    assert orphans_key(device.pk, "300") in client.kv

    handle_message(chunks[1], client=client)
    assert not AccessFlow.objects.filter(pk=old_flow_id).exists(), "末片后本轮未再命中的旧流应被清理"
    assert set(AccessFlow.objects.filter(hits__policy__device_id=device.pk).values_list("src_ip", flat=True)) == {"10.0.0.8", "10.0.0.9"}
    assert AccessFlowHit.objects.filter(policy__device_id=device.pk).count() == 2
    assert orphans_key(device.pk, "300") not in client.kv


@pytest.mark.django_db
def test_reset_retry_keeps_candidates_and_does_not_reset_again(monkeypatch):
    """首片重投（acks_late 重投/ACK 丢失）：见到候选标记说明首次已重置，直接增量重放。"""
    from analysis.access_stream import orphans_key
    from analysis.models import AccessFlow

    monkeypatch.setattr("analysis.access_stream._chunk_rows", lambda: 1)
    monkeypatch.setattr("analysis.access_stream._chunk_bytes", lambda: 1024 * 1024)
    device = _device("_t_as_retry_first")
    _seed_policy(device, "1")
    handle_message(_message(device))
    old_flow_id = AccessFlow.objects.get(src_ip="10.0.0.1").pk

    policy = Policy.objects.get(device=device, policy_id="1")
    policy.source_addresses.set(
        [
            AddressBook.objects.create(device=device, name="s2", address_type="host", ip_address="10.0.0.8"),
            AddressBook.objects.create(device=device, name="s3", address_type="host", ip_address="10.0.0.9"),
        ]
    )
    flows = collect_device_flows(device)
    chunks = [fields for fields, _count in encode_chunks(device, flows, batch_id="400")]
    client = _FakeClient()

    handle_message(chunks[0], client=client)
    raw_before = client.kv[orphans_key(device.pk, "400")]
    handle_message(chunks[0], client=client)
    assert client.kv[orphans_key(device.pk, "400")] == raw_before, "重投首片不能覆盖旧候选"
    assert AccessFlow.objects.filter(pk=old_flow_id).exists()

    handle_message(chunks[1], client=client)
    assert not AccessFlow.objects.filter(pk=old_flow_id).exists()


@pytest.mark.django_db
def test_consumer_waits_without_ack_when_chunk_needs_previous(monkeypatch):
    """前片未入库：分片抛 ChunkWaitingError，consumer 不 ack（留 PEL 等重投）"""

    def _waiting(fields, client=None):
        raise ChunkWaitingError("wait first chunk")

    monkeypatch.setattr("analysis.access_stream.handle_message", _waiting)
    client = _FakeClient()

    ConsumerCommand()._process(client, "100-0", {"flows": b"[]"})

    assert client.acked == []
    assert client.deleted == []
