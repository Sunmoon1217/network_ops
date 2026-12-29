"""Excel 批量导入：设备台账 / 机柜 / 设备组 / 配置文件。

放在 ingest 是因为最后一步要写 Git 配置仓库并投递采集任务，依赖方向保持
``ingest → assets``。Sheet 注册在 ``IMPORT_SHEETS``，上传与下载模板共用这一份表。
"""

import re
from pathlib import Path
from typing import Any, Callable, TypedDict

from assets.models import AssetAccess, Cabinet, CIObjectLink, CIType, ConfigurationItem, DataCenter, Device, DeviceGroup, DeviceGroupMember, DeviceModel, Room, SecurityZone, Vendor
from assets.services.access import ensure_ci_for_device
from configs.models import DeviceConfig
from core.repo import save_config

# Excel「配置文件」sheet 的 config_dir 列为空时的默认目录（容器内的 data 卷）；
# 宿主直跑通常不存在，表里显式填写 config_dir 即可。
DEFAULT_CONFIG_DIR = "/data/configs"


CONNECTION_CONFIG_MAP = {
    ("H3C", "switch"): {"connection_type": "napalm", "driver": "h3c_comware"},
    ("H3C", "router"): {"connection_type": "napalm", "driver": "h3c_comware"},
    ("锐捷", "switch"): {"connection_type": "netmiko", "driver": "ruijie_os"},
    ("思科", "firewall"): {"connection_type": "napalm", "driver": "asa"},
    ("山石", "firewall"): {"connection_type": "netmiko", "driver": "hillstone_stoneos"},
    ("F5", "slb"): {"connection_type": "netmiko", "driver": "f5_ltm"},
    ("F5", "gslb"): {"connection_type": "netmiko", "driver": "f5_gtm"},
    ("A10", "slb"): {"connection_type": "netmiko", "driver": "a10"},
}


def _get_connection_config(vendor_name, device_type):
    return CONNECTION_CONFIG_MAP.get(
        (vendor_name, device_type),
        {"connection_type": "netmiko", "driver": ""},
    )


def _import_datacenters(ws):
    created, updated, errors = 0, 0, []
    for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row[0]:
            continue
        name = str(row[0]).strip()
        defaults = {
            "address": str(row[1] or "").strip(),
            "contact": str(row[2] or "").strip(),
            "phone": str(row[3] or "").strip(),
            "remark": str(row[4] or "").strip(),
        }
        try:
            _, is_created = DataCenter.objects.update_or_create(name=name, defaults=defaults)
            created += 1 if is_created else 0
            updated += 0 if is_created else 1
        except Exception as e:
            errors.append(f"行 {row_idx}: {e}")
    return {"created": created, "updated": updated, "errors": errors}


def _import_rooms(ws):
    created, updated, errors = 0, 0, []
    for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row[0] or not row[1]:
            continue
        try:
            dc = DataCenter.objects.get(name=str(row[0]).strip())
            _, is_created = Room.objects.update_or_create(
                datacenter=dc,
                name=str(row[1]).strip(),
                defaults={"contact": str(row[2] or "").strip(), "remark": str(row[3] or "").strip()},
            )
            created += 1 if is_created else 0
            updated += 0 if is_created else 1
        except DataCenter.DoesNotExist:
            errors.append(f"行 {row_idx}: 数据中心 '{row[0]}' 不存在")
        except Exception as e:
            errors.append(f"行 {row_idx}: {e}")
    return {"created": created, "updated": updated, "errors": errors}


def _import_cabinets(ws):
    created, updated, errors = 0, 0, []
    for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row[0] or not row[1] or not row[2]:
            continue
        try:
            dc = DataCenter.objects.get(name=str(row[0]).strip())
            room = Room.objects.get(datacenter=dc, name=str(row[1]).strip())
            _, is_created = Cabinet.objects.update_or_create(
                room=room,
                name=str(row[2]).strip(),
                defaults={
                    "row": str(row[3] or "").strip(),
                    "total_u": int(row[4] or 42),
                    "power_capacity": float(row[5]) if row[5] else None,
                    "status": str(row[6] or "active").strip(),
                    "remark": str(row[7] or "").strip(),
                },
            )
            created += 1 if is_created else 0
            updated += 0 if is_created else 1
        except DataCenter.DoesNotExist:
            errors.append(f"行 {row_idx}: 数据中心 '{row[0]}' 不存在")
        except Room.DoesNotExist:
            errors.append(f"行 {row_idx}: 机房 '{row[1]}' 不存在")
        except Exception as e:
            errors.append(f"行 {row_idx}: {e}")
    return {"created": created, "updated": updated, "errors": errors}


def _import_security_zones(ws):
    created, updated, errors = 0, 0, []
    for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row[0]:
            continue
        try:
            _, is_created = SecurityZone.objects.update_or_create(
                name=str(row[0]).strip(),
                defaults={"color": str(row[1] or "#3b82f6").strip(), "description": str(row[2] or "").strip()},
            )
            created += 1 if is_created else 0
            updated += 0 if is_created else 1
        except Exception as e:
            errors.append(f"行 {row_idx}: {e}")
    return {"created": created, "updated": updated, "errors": errors}


#: 设备批量更新涉及的列（与逐行版 update_or_create 的 defaults 集合一致）
_DEVICE_IMPORT_FIELDS = ("device_type", "device_model", "idc", "cabinet", "security_zone", "u_position", "height", "remark")


def _import_devices(ws):
    """设备 Sheet 导入：批量版。

    语义与逐行版一致（同主机名后来者覆盖、机柜路径缺失只记错不拦行、接入端口
    /超时转换失败记行错误），但把每行约 10 条 SQL 压成「每种实体一次预查 + 设备
    与接入信息各一次批量落库」：厂商 / 型号 / 机柜路径 / 安全区先查后缺则批量建，
    设备 bulk_create + bulk_update，CI 映射批量取、接入信息按 (ci, ssh, purpose)
    唯一键批量 upsert。
    """
    from django.utils import timezone

    created, updated, errors = 0, 0, []

    # 第一遍：解析行。转换时机与旧版同点——U位 / 高度转换失败冒泡到 sheet 层（旧版在
    # defaults 里转换、不在 try 里），接入端口 / 超时转换失败记行错误且跳过接入信息
    # （旧版在接入 try 里转换）。
    items: list[dict] = []
    for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row[0]:
            continue
        username = str(row[13] or "").strip()
        password = str(row[14] or "").strip()
        item: dict = {
            "row_idx": row_idx,
            "hostname": str(row[0]).strip(),
            "ip_address": str(row[1] or "").strip(),
            "device_type": str(row[2] or "switch").strip(),
            "vendor_name": str(row[3] or "").strip(),
            "model_name": str(row[4] or "").strip(),
            "dc_name": str(row[5] or "").strip(),
            "room_name": str(row[6] or "").strip(),
            "cab_name": str(row[7] or "").strip(),
            "zone_name": str(row[8] or "").strip(),
            "u_position": int(row[9]) if row[9] else None,
            "height": int(row[10] or 1),
            "remark": str(row[11] or "").strip(),
            "with_account": False,
        }
        if username and password:
            item["username"] = username
            item["password"] = password
            item["account_type"] = str(row[12] or "").strip()
            item["enable_password"] = str(row[15] or "").strip()
            try:
                item["port"] = int(row[16] or 22) if row[16] else 22
                item["timeout"] = int(row[17] or 30) if row[17] else 30
            except (TypeError, ValueError) as e:
                errors.append(f"行 {row_idx} 接入信息: {e}")
            else:
                item["with_account"] = True
        items.append(item)

    # 厂商 / 型号：先查后缺则批量建（MySQL 的 bulk_create 不回填主键，按名字取回）
    vendor_names = sorted({item["vendor_name"] for item in items if item["vendor_name"]})
    vendors = {vendor.name: vendor for vendor in Vendor.objects.filter(name__in=vendor_names)}
    missing_vendors = [name for name in vendor_names if name not in vendors]
    if missing_vendors:
        Vendor.objects.bulk_create([Vendor(name=name) for name in missing_vendors], batch_size=500)
        vendors.update({vendor.name: vendor for vendor in Vendor.objects.filter(name__in=missing_vendors)})

    model_names = sorted({key[0] for key in {(item["model_name"], item["vendor_name"]) for item in items if item["model_name"] and item["vendor_name"]}})
    model_map = {(m.name, m.vendor_id): m for m in DeviceModel.objects.filter(name__in=model_names)} if model_names else {}
    missing_model_keys = {
        (item["model_name"], vendors[item["vendor_name"]].pk)
        for item in items
        if item["model_name"] and item["vendor_name"] and (item["model_name"], vendors[item["vendor_name"]].pk) not in model_map
    }
    if missing_model_keys:
        DeviceModel.objects.bulk_create([DeviceModel(name=name, vendor_id=vendor_id) for name, vendor_id in missing_model_keys], batch_size=500)
        model_map.update({(m.name, m.vendor_id): m for m in DeviceModel.objects.filter(name__in=model_names)})

    # 数据中心 / 机房 / 机柜 / 安全区：只读映射，缺失按旧版口径记行错误（设备行继续）
    dc_names = sorted({item["dc_name"] for item in items if item["dc_name"]})
    dcs = {dc.name: dc for dc in DataCenter.objects.filter(name__in=dc_names)}
    room_names = sorted({item["room_name"] for item in items if item["room_name"]})
    rooms = {(room.datacenter_id, room.name): room for room in Room.objects.filter(name__in=room_names)}
    cab_names = sorted({item["cab_name"] for item in items if item["cab_name"]})
    cabinets = {(cabinet.room_id, cabinet.name): cabinet for cabinet in Cabinet.objects.filter(name__in=cab_names)}
    zone_names = sorted({item["zone_name"] for item in items if item["zone_name"]})
    zones = {zone.name: zone for zone in SecurityZone.objects.filter(name__in=zone_names)}

    for item in items:
        vendor = vendors.get(item["vendor_name"]) if item["vendor_name"] else None
        item["device_model"] = model_map.get((item["model_name"], vendor.pk)) if item["model_name"] and vendor else None
        item["security_zone"] = zones.get(item["zone_name"]) if item["zone_name"] else None
        item["idc"] = item["cabinet"] = None
        if item["dc_name"] and item["room_name"] and item["cab_name"]:
            dc = dcs.get(item["dc_name"])
            room = rooms.get((dc.pk, item["room_name"])) if dc else None
            cabinet = cabinets.get((room.pk, item["cab_name"])) if room else None
            # dc 找到就落 idc（旧版 try 里 dc 先赋值的同款行为），三段有缺只记错
            item["idc"] = dc
            if cabinet is None:
                errors.append(f"行 {item['row_idx']}: 机柜路径 '{item['dc_name']}/{item['room_name']}/{item['cab_name']}' 不存在")
            else:
                item["cabinet"] = cabinet

    # 设备：按主机名拆新建 / 更新（同主机名重复行后来者覆盖），bulk 落库后取回全量映射
    hostnames = [item["hostname"] for item in items]
    existing_devices = {device.hostname: device for device in Device.objects.filter(hostname__in=hostnames)}
    device_creates: dict[str, Device] = {}
    device_updates: list[Device] = []
    for item in items:
        defaults = {
            "device_type": item["device_type"],
            "device_model": item["device_model"],
            "idc": item["idc"],
            "cabinet": item["cabinet"],
            "security_zone": item["security_zone"],
            "u_position": item["u_position"],
            "height": item["height"],
            "remark": item["remark"],
        }
        device = existing_devices.get(item["hostname"])
        if device is not None:
            for field, value in defaults.items():
                setattr(device, field, value)
            device_updates.append(device)
            updated += 1
        elif item["hostname"] in device_creates:
            device_creates[item["hostname"]] = Device(hostname=item["hostname"], **defaults)
        else:
            device_creates[item["hostname"]] = Device(hostname=item["hostname"], **defaults)
            created += 1
    if device_updates:
        Device.objects.bulk_update(device_updates, list(_DEVICE_IMPORT_FIELDS), batch_size=500)
    if device_creates:
        Device.objects.bulk_create(list(device_creates.values()), batch_size=500)
    devices = {device.hostname: device for device in Device.objects.filter(hostname__in=hostnames)}

    # CI 映射：批量取链接，缺失走逐条幂等兜底（并发安全），名称漂移合并成一次 bulk_update
    links = {link.source_id: link for link in CIObjectLink.objects.select_related("ci").filter(source_type=CIType.DEVICE, source_id__in=[device.pk for device in devices.values()])}
    now = timezone.now()
    ci_fixups: list[ConfigurationItem] = []
    for item in items:
        device = devices.get(item["hostname"])
        if device is None:  # 上一步新建/更新覆盖了全部主机名，映射必命中；守卫只为类型窄化
            continue
        link = links.get(device.pk)
        if link is None:
            item["ci"] = ensure_ci_for_device(device)
            continue
        item["ci"] = link.ci
        if link.ci.name != device.hostname:
            link.ci.name = device.hostname
            link.ci.updated_at = now
            ci_fixups.append(link.ci)
    if ci_fixups:
        ConfigurationItem.objects.bulk_update(ci_fixups, ["name", "updated_at"], batch_size=500)

    # 接入信息：按 (ci, ssh, purpose) 唯一键批量 upsert，同键重复行后来者覆盖；
    # 端口默认值逻辑（AssetAccess.save）在这里恒为显式 22，无需复刻
    access_wanted: dict[tuple[int, str], dict] = {}
    for item in items:
        ci_id = item["ci"].pk
        if item["ip_address"]:
            access_wanted[(ci_id, "default")] = {"address": item["ip_address"], "auth_type": "none", "port": 22, "enabled": True}
        if item["with_account"]:
            conn_config = _get_connection_config(item["vendor_name"], item["device_type"])
            access_wanted[(ci_id, item["account_type"] or "admin")] = {
                "address": item["ip_address"] or None,
                "driver": conn_config["driver"],
                "auth_type": "password",
                "username": item["username"],
                "password": item["password"],
                "enable_password": item["enable_password"],
                "port": item["port"],
                "timeout": item["timeout"],
                # 连接库（netmiko / napalm）不是敏感参数，留在 options 里不丢
                "options": {"connection_type": conn_config["connection_type"]},
                "enabled": True,
            }

    if access_wanted:
        existing_access = {
            (row.ci_id, row.purpose): row
            for row in AssetAccess.objects.filter(
                ci_id__in=sorted({ci_id for ci_id, _ in access_wanted}), access_type="ssh", purpose__in=sorted({purpose for _, purpose in access_wanted})
            )
        }
        access_creates: list[AssetAccess] = []
        access_updates: list[AssetAccess] = []
        access_update_fields: set[str] = set()
        for (ci_id, purpose), defaults in access_wanted.items():
            current = existing_access.get((ci_id, purpose))
            if current is None:
                access_creates.append(AssetAccess(ci_id=ci_id, access_type="ssh", purpose=purpose, **defaults, created_at=now, updated_at=now))
            else:
                for field, value in defaults.items():
                    setattr(current, field, value)
                    access_update_fields.add(field)
                current.updated_at = now
                access_updates.append(current)
        if access_creates:
            AssetAccess.objects.bulk_create(access_creates, batch_size=500)
        if access_updates:
            AssetAccess.objects.bulk_update(access_updates, sorted(access_update_fields | {"updated_at"}), batch_size=500)

    return {"created": created, "updated": updated, "errors": errors}


def _choice_key(raw, choices, default=None):
    """把表格里写的枚举值（如组类型）归一成模型的 key。

    key（``stack``）与显示名（``堆叠``）都接受，空值取 ``default``，识别不了返回 ``None`` 交给调用方报错。
    """
    text = str(raw or "").strip()
    if not text:
        return default
    for key, label in choices:
        if text in (key, label):
            return key
    return None


def _cell(row, idx):
    """按位置取单元格文本并 strip；行尾缺列 / 空单元格一律给空串（设备组 Sheet 里空值是常态）。"""
    if idx >= len(row) or row[idx] is None:
        return ""
    return str(row[idx]).strip()


def _split_device_names(text):
    """设备名单元格按中英文逗号 / 顿号 / 空白切开——一行填多台设备用。"""
    return [name for name in re.split(r"[,，、\s]+", text) if name]


def _parse_device_name(hostname):
    """按 ``NET-<数据中心+机柜位置>-<安全区>-<设备类型+编号>`` 拆设备名，返回 ``(安全区, 设备类型)``。

    - 首段必须是 ``NET``（大小写不敏感）、段数至少 4，否则返回 ``None``；
    - ``<数据中心+机柜位置>`` 自带 ``-`` 也认（``NET-SH01-R05-SEC-FW01``），所以安全区与设备类型
      按**最后两段**取——前提是这两段自己不再带 ``-``（安全区写成 ``DMZ-A`` 这种会拆错）；
    - 设备类型去掉尾部编号（``FW01`` → ``FW``），同组两台才能拼出同一个组名。
    """
    parts = hostname.split("-")
    if len(parts) < 4:
        return None
    zone, type_with_serial = parts[-2], parts[-1]
    device_type = re.sub(r"\d+$", "", type_with_serial)
    if not zone or not device_type:
        return None
    return zone, device_type


def _group_name(group_type, names):
    """组名**不由表格填**：

    - 非集群 = 主设备（第一台）hostname；
    - 集群 = 设备名结构里的「安全区 + 设备类型」：``NET-SH01-R05-SEC-FW01`` 与
      ``NET-SH01-R06-SEC-FW02`` → ``SEC-FW``（单台集群组同理）；
    - 任一台设备名不符合结构、或同行几台拆出的 ``(安全区, 类型)`` 不一致 → 回退第一台 hostname。
    """
    if group_type != "cluster":
        return names[0]
    parsed = [_parse_device_name(hostname) for hostname in names]
    if all(item is not None for item in parsed) and len(set(parsed)) == 1:
        first = parsed[0]
        if first is not None:
            zone, device_type = first
            return f"{zone}-{device_type}"
    return names[0]


def _device_roles(group_type, count):
    """角色按位置推，不填表：非集群第一台 = 主、第二台 = 备，其余 = 成员；集群内全部 = 成员。"""
    if group_type == "cluster":
        return ["member"] * count
    roles = ["member"] * count
    roles[0] = "master"
    if count > 1:
        roles[1] = "backup"
    return roles


def _import_device_groups(ws):
    """设备组 Sheet：组类型 | 设备名(多个用逗号分隔) | 描述，**一行 = 一个设备组**。

    组名与角色都不用填，由导入推出来（见 ``_group_name`` / ``_device_roles``）——设备组除集群
    外都是 1–2 台成组，逐格填组名 / 角色纯属重复劳动。三条硬规矩：

    - 行里的设备必须都已存在，缺任一台**整行报错、不建半截组**（设备 Sheet 排在前面）；
    - 行是该组的**完整快照**：不在这一行里的既有成员会被摘掉，改了组成以本次为准；
    - 计数一行 = 一个设备组（created = 新建组，updated = 已有组被再次导入）。
    """
    created, updated, errors = 0, 0, []
    for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        cells = [_cell(row, i) for i in range(3)]
        if not any(cells):
            continue  # 整行空白

        group_type = _choice_key(cells[0], DeviceGroup.GROUP_TYPE_CHOICES, default="single")
        if group_type is None:
            keys = "/".join(k for k, _ in DeviceGroup.GROUP_TYPE_CHOICES)
            errors.append(f"行 {row_idx}: 未知组类型 '{cells[0]}'，可选 {keys}")
            continue

        names = _split_device_names(cells[1])
        if not names:
            errors.append(f"行 {row_idx}: 缺少设备名")
            continue

        found = {device.hostname: device for device in Device.objects.filter(hostname__in=names)}
        missing = [hostname for hostname in names if hostname not in found]
        if missing:
            errors.append(f"行 {row_idx}: 设备 '{', '.join(missing)}' 不存在，请先导入设备")
            continue
        devices = [found[hostname] for hostname in names]

        name = _group_name(group_type, names)
        roles = _device_roles(group_type, len(devices))
        try:
            group, group_created = DeviceGroup.objects.update_or_create(
                name=name,
                defaults={"group_type": group_type, "description": cells[2]},
            )
            for device, role in zip(devices, roles):
                DeviceGroupMember.objects.update_or_create(group=group, device=device, defaults={"device_role": role})
            group.members.exclude(device__in=devices).delete()
        except Exception as e:
            errors.append(f"行 {row_idx}: {e}")
            continue

        created += 1 if group_created else 0
        updated += 0 if group_created else 1

    return {"created": created, "updated": updated, "errors": errors}


def _import_configs(ws):
    from ingest.workflow import submit_config_job

    created, skipped, errors = 0, 0, []
    #: 本次导入建出来的「导入配置」任务 id，前端据此提示「已创建 N 个后台任务」
    task_ids: list[int] = []

    for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row[0]:
            continue

        hostname = str(row[0]).strip()
        filename = row[1] and str(row[1]).strip() or hostname + ".txt"
        # config_dir 为空时取默认目录（容器内 /data/configs，见 DEFAULT_CONFIG_DIR）
        config_dir = str(row[2] or "").strip() or DEFAULT_CONFIG_DIR

        try:
            device = Device.objects.get(hostname=hostname)
        except Device.DoesNotExist:
            errors.append(f"行 {row_idx}: 设备 '{hostname}' 不存在，请先导入设备")
            continue

        config_path = Path(config_dir) / filename

        if not config_path.exists():
            errors.append(f"行 {row_idx}: 配置文件不存在: {config_path}")
            continue

        try:
            config_text = config_path.read_text(encoding="utf-8")
        except Exception as e:
            errors.append(f"行 {row_idx}: 读取失败: {e}")
            continue

        if not config_text.strip():
            errors.append(f"行 {row_idx}: 配置文件为空")
            continue

        try:
            commit_hash = save_config(hostname, config_text, message=f"import: {hostname} config")
        except Exception as e:
            errors.append(f"行 {row_idx}: 保存到 Git 失败: {e}")
            continue

        # 用「先查后建」而不是 update_or_create：重复导入同一版本时不该动已解析好的
        # config_json（created=False 又不会重新解析，结果就永久丢了）。
        # 批量导入不在请求里跑流水线，按份投 Celery 链，见 handbook/assets.md
        if DeviceConfig.objects.filter(device=device, git_commit_hash=commit_hash).exists():
            skipped += 1
            continue

        config = DeviceConfig(device=device, git_commit_hash=commit_hash, config_json={})
        config.save()
        try:
            task_ids.append(submit_config_job(config.pk).pk)
        except Exception as e:
            errors.append(f"行 {row_idx}: 配置已保存，但投递解析任务失败: {e}")
        created += 1

    return {"created": created, "skipped": skipped, "errors": errors, "task_ids": task_ids}


# 导入支持的 Sheet：**清单 / 顺序 / 列头 / 导入函数的唯一来源**。
# `import_excel` 按它逐个分发，模板下载接口按它生成表头——两边读同一份表，加删 Sheet 只改这里。
# 列头必须与各 `_import_*` 里按下标取的列严格对齐（改列头 = 改导入函数，反之亦然）。
class _ImportSheetSpec(TypedDict):
    """IMPORT_SHEETS 一项：表头列 + 处理函数。"""

    headers: list[str]
    importer: Callable[[Any], dict]


IMPORT_SHEETS: dict[str, _ImportSheetSpec] = {
    "数据中心": {
        "headers": ["名称", "地址", "联系人", "电话", "备注"],
        "importer": _import_datacenters,
    },
    "机房": {
        "headers": ["数据中心", "机房名称", "联系人", "备注"],
        "importer": _import_rooms,
    },
    "机柜": {
        "headers": ["数据中心", "机房", "机柜编号", "排", "U数", "功率", "状态", "备注"],
        "importer": _import_cabinets,
    },
    "安全区": {
        "headers": ["名称", "颜色", "描述"],
        "importer": _import_security_zones,
    },
    "设备": {
        "headers": [
            "主机名",
            "IP",
            "类型",
            "厂商",
            "型号",
            "数据中心",
            "机房",
            "机柜",
            "安全区",
            "U位",
            "高度",
            "备注",
            "账号类型",
            "用户名",
            "密码",
            "Enable密码",
            "端口",
            "超时",
        ],
        "importer": _import_devices,
    },
    # 排在「设备」之后：行里的设备必须已存在。组名 / 角色不填表，由导入推（见 _import_device_groups）
    "设备组": {
        "headers": ["组类型", "设备名(多个用逗号分隔)", "描述"],
        "importer": _import_device_groups,
    },
    "配置文件": {
        "headers": ["主机名", "文件名(可选)", "配置目录(可选)"],
        "importer": _import_configs,
    },
}
