"""AddressBook Saver 测试。

用 Hillstone 解析器的**真实产出**驱动（模板用动态组名 ``addresses.{{ name }}``，
地址簿名在字典键上），避免测试里手搓结构与模板脱节。
"""

import pytest

from assets.models import Device
from configs.models import AddressBook
from configs.parsers.factory import ParserFactory
from configs.savers.firewall import AddressBookSaver

HILLSTONE_ADDRESSES = """address "office"
  ip 10.0.0.0/24
exit
address "web-servers"
  host 1.1.1.1
  host 2.2.2.2
  range 3.3.3.1 3.3.3.10
exit
"""


def _parsed() -> dict:
    return ParserFactory.get_parser_by_keys("Hillstone", "firewall").parse(HILLSTONE_ADDRESSES)


@pytest.mark.django_db
def test_address_book_parent_and_children():
    """地址簿建父记录，各地址条目作为子记录挂在 parent 下"""
    device = Device.objects.create(hostname="_t_ab_fw", device_type="firewall")

    created, updated = AddressBookSaver().save(device, _parsed())
    # 2 个父地址簿 + office 的 1 个子网 + web-servers 的 2 主机 1 范围
    assert (created, updated) == (6, 0)

    office = AddressBook.objects.get(device=device, name="office", address_type="addressbook")
    assert office.parent is None
    subnet = AddressBook.objects.get(device=device, parent=office)
    assert subnet.address_type == "subnet"
    assert (str(subnet.ip_start), str(subnet.ip_end), subnet.ip_netmask) == ("10.0.0.0", "10.0.0.255", "24")


@pytest.mark.django_db
def test_host_and_range_entries():
    device = Device.objects.create(hostname="_t_ab_host", device_type="firewall")
    AddressBookSaver().save(device, _parsed())

    web = AddressBook.objects.get(device=device, name="web-servers", address_type="addressbook")
    children = AddressBook.objects.filter(device=device, parent=web)
    assert children.count() == 3

    singles = sorted((str(ip), prefix) for ip, prefix in children.filter(address_type="subnet").values_list("ip_start", "ip_netmask"))
    assert singles == [("1.1.1.1", "32"), ("2.2.2.2", "32")]

    address_range = children.get(address_type="range")
    assert (str(address_range.ip_start), str(address_range.ip_end)) == ("3.3.3.1", "3.3.3.10")


@pytest.mark.django_db
def test_address_book_is_idempotent():
    """同一份解析结果重复入库不得产生重复记录"""
    device = Device.objects.create(hostname="_t_ab_idem", device_type="firewall")
    saver = AddressBookSaver()
    parsed = _parsed()

    assert saver.save(device, parsed)[0] == 6
    assert saver.save(device, parsed) == (0, 0), "值未变不算更新（差异更新只计真实变化行）"
    assert AddressBook.objects.filter(device=device).count() == 6


@pytest.mark.django_db
def test_address_reference_goes_to_description():
    """address "其他地址簿" 的引用模型没有对应字段，落进 description"""
    device = Device.objects.create(hostname="_t_ab_ref", device_type="firewall")
    parsed = {"addresses": {"combined": {"host": ["1.1.1.1"], "addresses": ["office", "web"]}}}

    AddressBookSaver().save(device, parsed)

    child = AddressBook.objects.get(device=device, ip_start="1.1.1.1")
    assert "引用: office, web" in child.description


@pytest.mark.django_db
def test_invalid_address_is_skipped():
    """非法地址不能写进 GenericIPAddressField，直接跳过"""
    device = Device.objects.create(hostname="_t_ab_bad", device_type="firewall")
    parsed = {"addresses": {"mixed": {"host": ["1.1.1.1", "not-an-ip"]}}}

    assert AddressBookSaver().save(device, parsed) == (2, 0)  # 1 个父 + 1 个有效子
    assert AddressBook.objects.filter(device=device, address_type="subnet").count() == 1


@pytest.mark.django_db
def test_cidr_and_single_ip_become_subnet():
    """带 / 的按子网（起止+前缀）；不带 / 的单 IP 归 subnet /32。"""
    device = Device.objects.create(hostname="_t_ab_cidr", device_type="firewall")
    parsed = {"addresses": {"mixed": {"ip": ["10.0.0.0/24", "10.0.0.5"]}}}

    AddressBookSaver().save(device, parsed)

    entries = {(str(item.ip_start), str(item.ip_end), item.ip_netmask) for item in AddressBook.objects.filter(device=device, address_type="subnet")}
    assert entries == {("10.0.0.0", "10.0.0.255", "24"), ("10.0.0.5", "10.0.0.5", "32")}


@pytest.mark.django_db
def test_legacy_list_shape_with_name_field():
    """兼容带 name 字段的 address_books 列表形态"""
    device = Device.objects.create(hostname="_t_ab_legacy", device_type="firewall")
    parsed = {"address_books": [{"name": "legacy", "ip": ["192.168.0.0/24"]}]}

    assert AddressBookSaver().save(device, parsed) == (2, 0)

    parent = AddressBook.objects.get(device=device, name="legacy", address_type="addressbook")
    child = AddressBook.objects.get(device=device, parent=parent)
    assert (str(child.ip_start), str(child.ip_end), child.ip_netmask) == ("192.168.0.0", "192.168.0.255", "24")


@pytest.mark.django_db
def test_empty_payload_is_noop():
    device = Device.objects.create(hostname="_t_ab_empty", device_type="firewall")
    assert AddressBookSaver().save(device, {}) == (0, 0)
    assert AddressBook.objects.filter(device=device).count() == 0


@pytest.mark.django_db
def test_domain_entries_use_host_field():
    """host 关键字里域名进 host 字段并归一；同位置的 IP 仍归 subnet。"""
    device = Device.objects.create(hostname="_t_ab_domain", device_type="firewall")
    parsed = {"addresses": {"domains": {"host": ["Example.COM.", "*.Example.com", "10.0.0.9"]}}}

    AddressBookSaver().save(device, parsed)

    parent = AddressBook.objects.get(device=device, name="domains", address_type="addressbook")
    children = AddressBook.objects.filter(device=device, parent=parent)
    assert sorted(children.filter(address_type="host").values_list("host", flat=True)) == ["*.example.com", "example.com"]
    ip_child = children.get(address_type="subnet")
    assert (str(ip_child.ip_start), str(ip_child.ip_end), ip_child.ip_netmask) == ("10.0.0.9", "10.0.0.9", "32")
