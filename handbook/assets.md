# assets：资产模型、API 与导入

## 模型

模型用 `apps/assets/models/` 包，`__init__.py` **只做 re-export、不写模型定义**，并用
`__all__` 显式列出全部公开名字（与 `analysis/models/` 同一套做法，不用 `noqa: F401`）。
**不能同时留 `models.py` 与 `models/`**（包优先，单文件被静默忽略）。
`from assets.models import X` 与 `app_label` 不变：模型类在包内换文件只影响 Python 路径，
迁移只认 `app_label` + 模型名，历史迁移不受影响（2026-12 分组重构实测零迁移）。

### 地址簿（`configs.AddressBook`）

- `address_type="host"` 是**域名**（`host` 字段，如 `example.com` / `*.example.com`，由
  `netops.utils.domain.canon_domain_or_none` 归一）；`ip_address` 列已删。
- IP 形态统一用 `ip_start` / `ip_end`：单 IP 归 `subnet`（`ip_netmask="32"` / `"128"`），
  子网带前缀长度文本，`range` 保持起止地址；`ip_netmask` 是文本列（展示/回溯用）。

### 模块分组（2026-12 重构）

原 `network.py`（历史单文件 `models.py` 的搬运）按域拆成四个内聚文件；配置行
（`ConfigBase` 与全部子类）已迁往 `configs`（见
[`design/assets-configs.md`](design/assets-configs.md)），assets 终态达成——只留
DCIM / 设备台账 / IPAM / CI 台账：

| 模块 | 职责 | 模型 |
|------|------|------|
| `dcim.py` | 位置维度（不是资产，不进 CI） | SecurityZone, DataCenter, Room, Cabinet + `cabinet_location_label` |
| `device.py` | 设备台账 | Vendor, DeviceModel, Device, DeviceGroup, DeviceGroupMember, ServerOwner |
| `ipam.py` | IPAM（软资产，T4 登记） | Tag, Subnet, IPAddress, SubnetUsageLog |
| `topology.py` | 图数据（单模型） | Topology |
| `ci.py` | 统一配置项体系（T1） | CIType, ConfigurationItem, `_CIExtension`, PhysicalServer, VirtualMachine, DatabaseInstance, ApplicationService |
| `access.py` | 接入信息 | AccessType, AssetAccess, AccessCommand |
| `registry.py` | 存量登记（T4） | CIObjectLink |
| `relations.py` | 统一关系表（T3） | CIRelationship |
| `soft_assets.py` | 软资产归并（T4） | DomainAsset, LoadBalancerService |
| `cloud.py` | 云资源缓存 | AliyunVPC, AliyunVSwitch, AliyunVRouterTable |

包内依赖单向无环：`dcim`（零依赖）← `device` ← `ipam`；`ci` 只依赖 `dcim`（机柜外键）；
`access` / `registry` / `soft_assets` 只依赖 `ci`。配置解析产物都继承 `configs.ConfigBase`，
`purge_configs` 用 `ConfigBase.__subclasses__()` 运行时枚举清理，台账模型刻意不继承它。

### 模型关系（外键 / 关联一览）

| 关系 | 删除行为 | 说明 |
|------|----------|------|
| `Room → DataCenter`、`Cabinet → Room` | CASCADE | DCIM 三层链，机房 / 机柜随上层删除 |
| `Device → device_model → vendor` | CASCADE | 型号 / 厂商删除则关联设备无意义 |
| `Device → idc / cabinet / security_zone` | SET_NULL | 位置与分区删了设备还在；`idc` 是直挂数据中心的旧字段，与 `cabinet` 链并存 |
| `DeviceGroupMember → group + device` | CASCADE | `(group, device)` 唯一；同一设备可进多个组 |
| `PhysicalServer.cabinet → Cabinet` | SET_NULL | 位置二态见下文「实物资产位置二态」 |
| `IPAddress → subnet / security_zone / device` | SET_NULL | 资产身份是 IP 自身，不依赖归属 |
| `Subnet.parent → self`、`Subnet.tags M2M Tag`、`SubnetUsageLog → subnet` | CASCADE | 网段树 / 标签 / 使用率快照 |
| 4 张 `_CIExtension` 扩展表、`CIObjectLink`、`AssetAccess` → `ConfigurationItem` | CASCADE / OneToOne | 公共属性上收主表；扩展 `save()` 校验 `ci_type` 匹配 |
| `CIRelationship` 两端 | 无外键 | 只存 `ci_id` 字符串，引用完整性由序列化器录入时校验（孤儿行代价见「统一关系表」） |
| `cloud.py` 三表 | 无源表外键 | 外部事实的副本，可整表重建 |
| `ServerOwner` / `Topology` | 独立 | 人工维护映射 / 图数据 JSON，不挂任何外键 |

两条容易踩的：`Topology` 是单模型，图数据存 `graph_data` JSON，没有独立的节点/边表；
`Device` 不再存地址，管理地址与凭据统一在 `AssetAccess`（见下文「资产接入信息」）。

### 资产接入信息（AssetAccess）

一条 `(ci, access_type, purpose)` 唯一，挂 `ConfigurationItem`，只允许
`device` / `physical_server` / `virtual_machine` 三类（`save()` 校验）。接入方式
`ssh/snmp/ipmi/netconf/http/telnet/winrm`，用途 `default/admin/operator/readonly`；
端口填 0 时按方式取默认值（ssh 22 / snmp 161 / ipmi 623 / netconf 830 / http 443 /
telnet 23 / winrm 5985）。

- **管理地址优先带外**是录入规则，不是字段：虚拟机没有带外，自然用带内地址；
  当前没有消费方，所以不落 `network_plane`。
- **堆叠组只有主设备（配置属主）持有接入信息**，备机共用主设备的管理地址；
  采集侧先 `resolve_config_owner` 再取属主的 SSH 行。
- **凭据只从 `assets.services.access` 读**：`get_access` / `get_enabled_access` /
  `primary_address` / `bulk_primary_addresses` / `with_management_address` /
  `to_connector_kwargs`。HTTP 不提供任何凭据接口（只有 admin）。
- 纯文本存储与 `core.IntegrationCredential` 一致，本轮不做加密；`options` 只放非敏感协议参数。
- 常用命令在 `AccessCommand` 表：`access` 外键，一条对应一种查询需求（`name` + `commands`
  JSON 列表，一条或多条命令），`(access, name)` 唯一，`sort_order` / `enabled` 控制顺序与
  启用；后台在接入行 inline 维护。取数接口是 ingest 的 autotask 客户端
  `fetch_device_display_info(mgt_ip)`（POST `/devices/device-display-info/`，payload
  `{"distination_ip": ..., "config": "command"}`，外部字段拼写原样保留）。
- Console 不是接入方式：反向串口 Console 交换机是独立的一对多关系，后续单独建表。

`ConfigBase` 化的代价与 `LtmPoolMember` 的 `pool_name` 取舍见 [`ingest.md`](ingest.md)。

几条约束的理由：

| 模型 | 约束 | 为什么 |
|------|------|--------|
| `Service` | 行级自然键 `(device, name, protocol, port, port2)` | 一个服务名允许多行端口定义（`tcp 22` 与 `udp 53` 各一行）。2026-09 前按 `(device, name)` 唯一，多协议端口被迫合并进一条 protocol/port，udp 语义直接丢失。仍按设备隔离：不同设备可以有同名服务 |
| `LtmPoolMember` | 唯一性带 `port` | F5 同一节点可以在多个端口上做成员；剥掉 `/Common/node_a:80` 的端口后 name 都是 `node_a`，只约束 name 会误杀 |
| `NatRule` | 三个匹配维度 `blank=True` | 不同厂商能提供的信息差别很大（cisco 的 nat group 只有 host/public_ip，完全给不出 service） |
| `Subnet.network` 及同类 CIDR 字段 | `max_length=45` | IPv6 CIDR 全展开最长 43 字符（`ffff:...:ffff/128`），18 只够 IPv4 |

## 统一配置项体系（T1）

现阶段目标是**资产信息的录入与查询**（见 [`roadmap.md`](roadmap.md)「现阶段目标与范围边界」），
不含生命周期管理。这一层给所有资产一个跨类型的统一身份与查询入口，是 T2 业务归属、
T3 统一关系表、T6 统一资产目录的基础。

| 模型 | 作用 |
|------|------|
| `ConfigurationItem` | 主表：`ci_id` / `ci_type` / `name` / `description` / `tags` / `monitor_status` / **`asset_kind`** / **`owner`** / **`applicant`** + 时间戳；公共属性与大类级属性上收在这里 |
| `PhysicalServer` | **硬资产**：1 类，一对一挂主表（`_CIExtension` 抽象基类） |
| `VirtualMachine` / `DatabaseInstance` / `ApplicationService` | **软资产**：3 类，同样一对一挂主表；优先人工录入 |

### 资产大类与大类级属性（2026-12 起落库）

`asset_kind`（`physical` 硬资产 / `soft` 软资产）**落库**（`save()` 按 `ci_type` 派生回填，
`editable=False`）——大类现在有功能职责：决定启用哪组大类级属性。组合的唯一权威定义是
`KIND_ATTRS` 常量（模型层，序列化器 / admin / API 过滤从它派生）：

| 大类 | 判据 | 类型 | 大类级属性（主表列） | 专属位置信息 |
|---|---|---|---|---|
| 硬资产 `physical` | 有物理实体 | `DEVICE`、`PHYSICAL_SERVER` | `owner` 负责人 | 实体表的机柜链 U 位 / 存储位置二态（`racked` / `location_display`），**不上收主表**（避免与实体表双写漂移） |
| 软资产 `soft` | 无物理实体，身份来自自身全局标识，设备只是部署位置之一 | `VIRTUAL_MACHINE`、`DATABASE_INSTANCE`、`APPLICATION_SERVICE`、`SUBNET`、`IP_ADDRESS`、`DOMAIN`、`LOAD_BALANCER_SERVICE` | `applicant` 申请人 | 无（部署关系归 T3） |

`save()` 按 `KIND_ATTRS` 清空对侧属性（硬资产的 `applicant`、软资产的 `owner`）——大类决定
属性集，不靠 UI 约束；对侧写入会被静默清掉，契约测试锁住。MTI（`CI → PhysicalAsset → 类型表`）
被否：Device / IPAddress / Subnet 走登记旁路不在继承树内，大类层会撕裂；类型表 mixin 被否：
跨类查询要 UNION。主表列组合 + `KIND_ATTRS` 显式映射兼得可读性与零 JOIN 单表查询。

### 软资产唯一性定义

| 软资产类型 | 唯一键 | 层级 |
|---|---|---|
| `virtual_machine` | `hostname`（必填） | `uni_vm_hostname`（迁移 0047） |
| `database_instance` | `(host_name, port)`（必填） | `uni_db_host_port`；`port` 为 NULL 不参与唯一（MySQL NULL 互不相等），必填由序列化器强制 |
| `application_service` | `name` | 主表 `uni_ci_type_name` |
| `domain` | `fqdn`（小写去尾点） | T4 归一键，已有 |
| `load_balancer_service` | `asset_key`（VIP#port） | T4 归一键，已有 |
| `subnet` / `ip_address` | `network` / `ip_address` | 来源表唯一，已有 |
| **全类型兜底** | `(ci_type, name)` | 主表 `uni_ci_type_name`（迁移 0046），防任何路径下同名同类型重复登记 |

存量清洗在迁移内完成：`asset_kind` 回填、`(ci_type, name)` 重名与 VM / DB 空值 / 重复组合
按「老者保留、新者追加 `-N` 后缀」改名；迁移前用 mysqldump 全库备份，数据恢复以 dump 为准。

### 资产分类边界

`CIType` **只登记资产**，按 `PHYSICAL_TYPES` / `SOFT_TYPES` 两个 frozenset 分组
（`asset_kind` 落库值由它派生）：

| 类 | 判据 | 类型 |
|---|---|---|
| 硬资产 | 有物理实体 | `DEVICE`、`PHYSICAL_SERVER` |
| 软资产 | 无物理实体，身份来自自身全局标识，设备只是部署位置之一 | `VIRTUAL_MACHINE`、`DATABASE_INSTANCE`、`APPLICATION_SERVICE`、`SUBNET`、`IP_ADDRESS`、`DOMAIN`、`LOAD_BALANCER_SERVICE` |
| 设备内部功能 / 状态 | 身份是 `(设备, 名称/编号)`，强依赖所属设备、跨设备无独立身份 | `Vlan` / `Vrf` / `Interface` / `Route` / `ArpMac` 及 25 个 `ConfigBase` 子类的其余部分（模型现居 `configs.models`，判据不变） |
| 位置维度 | 不是资产，是位置 | DCIM：`DataCenter` / `Room` / `Cabinet` |
| 关系 / 元数据 / 日志 | 不是资产 | `DeviceGroup*`、T3 关系表、字典表、时序日志等 |

**软资产有两种来源**，别混：

| 来源 | 类型 | 做法 |
|---|---|---|
| 人工登记 / 独立资产表 | 虚拟机、数据库实例、应用服务（T1 已建）、`IPAddress`、`Subnet` | 已经是资产实体，直接登记进 CI 主表 |
| 从配置行归并 | 域名（`DOMAIN`）、负载均衡服务（`LOAD_BALANCER_SERVICE`） | `GtmWideip` / `LtmVirtualServer` 是**某台设备上的一条配置行**，不是资产；T4 按归一键（FQDN 小写去尾点 / `VIP#port`，IPv6 用 `#`）跨设备归并成一条资产，设备退居「部署位置」多值。落地形态见下文「软资产归并（T4）」 |

所以域名 / LB **不是**给配置行加个 `ci_id` 就算完 —— 那样一个域名会变成 N 条资产。
归并结果要有专属扩展表落库（不能每次请求实时算），配置行只在资产详情 / 展开时查，
资产列表在主表上做 SQL 分页。

几条容易踩的：

- **`ci_id` 是稳定锚点，不是主键也不是名字**：格式 `CI-<12位hex>`，创建时生成、之后永不改；
  T15 自动纳管会把它写进 Zabbix 主机标签，改名等于锚点失效。类型**不**编进标识，纳管按
  `ci_type` 字段路由实例。序列化器与 admin 都把它设为只读。
- **CI 台账刻意不继承 `ConfigBase`**：`purge_configs` 靠 `ConfigBase.__subclasses__()` 枚举清理
  配置解析产物（见 [`ingest.md`](ingest.md)），CI 是人工录入 / 导入维护的台账，不能被一并清掉。
  契约测试 `tests/assets/test_configuration_item.py` 锁住这条。
- **`monitor_status` 是 T15 状态回写的预留落点**：与业务状态分离，现阶段只是空字段、只读，
  不接任何回写 / 对账逻辑。T2 的业务归属字段（负责人 / 业务 / 部门 / 环境）是告警富化的数据源，
  字段命名要按「能直接塞进告警上下文」来定。
- **`ci_type` 类型词汇集中在 `CIType`**（字符串常量，不用 `Enum`——同值字符串与 Enum 成员哈希不同，
  作为 dict 键会查不到）。只登记 9 类资产；`DOMAIN` / `LOAD_BALANCER_SERVICE` 是**软资产类型**，
  刻意不叫配置模型名（`GTM_WIDEIP` / `LTM_VIRTUAL_SERVER`），避免又被当成配置行。
  趁 `ConfigurationItem` 无存量数据连常量值一起改了，旧值不保留兼容。
- **扩展模型必须挂在匹配类型的 CI 上**：模型 `save()` 抛 `ValueError` 兜住 ORM 直写，
  序列化器 `CIExtensionSerializerMixin` 在 API 层挡成 400（否则 ValueError 会变 500）。
- **关系不在这里建外键**：VM→宿主机、DB→主机等归 T3 统一关系表（只存 `ci_id` + 关系类型），
  扩展模型里只留 `host_name` 之类的名字字段，避免每加一类资产都回改字段。

API（`/api/assets/`）：`configuration-items/`（列表支持 `?ci_type=`、`?kind=physical|soft`、
`?owner=`、`?applicant=`、`search`（含 owner / applicant）、分页）、
`physical-servers/`、`virtual-machines/`、`database-instances/`、`application-services/`。
列表分页走全局 `StandardPagination`，统一检索直接在主表上做（大类与归属列都在主表，
**零 JOIN**），不需要把配置链全量算进内存。

### 实物资产位置二态（上架 ⇄ 存储）

实物资产只有 `Device` 与 `PhysicalServer` 两类载体，位置口径同款：**上架状态不落字段，
由 `cabinet` 是否为空派生**（`racked` 属性）——落状态字段必然与机柜外键漂移。

| 状态 | 判据 | 展示（`location_display`） | 字段 |
|------|------|------|------|
| 已上架 | `cabinet` 非空 | `数据中心 / 机房 / 机柜 U<起始U位>`（`cabinet_location_label` 拼 `Cabinet.__str__` 链） | `cabinet` FK（`SET_NULL`）+ `u_position`；占用 U 数设备侧是 `height`、物理机侧是 `u_size` |
| 未上架 | `cabinet` 为空 | `storage_location` 文本（库房 / 货架，自由录入） | `storage_location`；两者都空给空串（未录入，不算错误） |

- 下架 = 清空 `cabinet`，`storage_location` 保留作去向记录；机柜删除 `SET_NULL`，不连带删资产台账。
- API：序列化器带只读 `racked` / `location_display`；`devices/` 与 `physical-servers/` 都支持
  `?racked=true|false`（机柜容量统计用 true、库存盘点用 false；其它值忽略）。
- 软资产没有位置概念：虚拟机 / 数据库实例 / 应用服务的「在哪」是部署关系，归 T3（`runs_on` 等），
  不为它们造位置字段，也不需要「物理资产 / 软资产」中间分类层——位置是实物资产专属属性，放各自表上。
- 迁移 `0045_device_storage_location_physicalserver_cabinet_and_more`：`Device.storage_location` + `PhysicalServer` 位置四字段。

## 统一关系表（T3）

T3 只做**跨类型关系的录入与查询**，不物化传递闭包、不替代现有外键 / M2M。

| 模型 | 作用 |
|------|------|
| `CIRelationship` | 一条直接关系：`src_ci_id --[relation_type]--> dst_ci_id` + 时间戳 |
| `CIRelationType` | 六类关系词汇：`runs_on` / `depends_on` / `deployed_on` / `connected_to` / `located_in` / `member_of` |

几条约定：

- **两端存 `ci_id` 字符串，不建外键**：关系两端可以是任意 CI 类型（含 T4 归并出的域名 / 负载均衡
  服务资产），用 FK 会把类型绑死。引用完整性由序列化器在录入时校验 `ci_id` 存在，数据库层只约束
  `(src, dst, type)` 唯一与禁止自环；代价是 CI 删除后可能留孤儿行，批量清理等 T4 之后补。
- **上级归属只存最近一跳**：VM `runs_on` 物理机、物理机 `located_in` 机柜，只存这两条，
  不额外存 VM `located_in` 机柜。多跳遍历是 T7 关系图谱的事，别加 `depth` / `path` 字段。
- **现有专用外键 / M2M 保留为强约束**：`Interface.vrf`、`Policy.services` 等照旧，本表只补跨类型弱关联。
- 刻意不继承 `ConfigBase`，避免被 `purge_configs` 枚举清理；契约测试 `tests/assets/test_ci_relationship.py` 锁住。

API：`/api/assets/ci-relationships/`（列表支持 `?ci_id=` 命中任一端、`?src_ci_id=`、`?dst_ci_id=`、
`?relation_type=`、`search`、分页）。写入走全局 `IsOperatorOrReadOnly`。

## 软资产归并（T4）

T4 把**域名 / 负载均衡服务**从「某台设备上的一条配置行」归并成「一条独立资产」。
`GtmWideip`（`(device, name, rtype)` 唯一）与 `LtmVirtualServer`（`(device, name)` 唯一）
都是 `ConfigBase` 子类、一设备一行、跨设备重复；归并后的资产一行一个
`fqdn#rtype#内外网`（域名）/ 一个 `VIP#port`（服务），设备退居「部署位置」多值。

**现有 43 张模型零改动**：配置行保持权威、不动不删；DCIM 算位置维度不进 CI；
设备内部功能（Vlan / Vrf / Interface / Route / ArpMac 等）只作资产明细，不进 CI。
存量资产（`Device` / `IPAddress` / `Subnet`）**登记进 CI 主表**（不复制字段、不走 T6 union），
见下文「存量资产登记（T4）」。

### 为什么必须有专属扩展表

| 做法 | 结论 |
|---|---|
| 只在 `ConfigurationItem` 插一条，专属字段塞 `tags` / JSON | 不行：违背蓝图「公共属性上收、**专属属性留类型扩展**」，T1 已用 `_CIExtension` 确立同一模式 |
| 不落表，每次请求从配置行实时归并 | 不行：等于 `apps/analysis/api/groups/ltm.py` 的 `_build_rows` 全量算完再切页，换页重新计算全量 |
| **新增 2 张 `_CIExtension` 扩展表 + 归并结果落库** | **采用**：列表读主表 + 扩展表做 SQL 分页，详情 / 关联从扩展表取 |

这不是「复制配置」，粒度不同：配置行按 `(device, name)`、跨设备重复；资产按归一键跨设备去重，
是更高一层的实体。配置行只在详情 / 展开时作为证据反查。

### 两张扩展表

| 模型 | `ci_type` | 归并键 | 专属字段（归并产出） |
|---|---|---|---|
| `DomainAsset` | `DOMAIN` | `(fqdn, rtype, scope)` 三字段联合唯一；CI 名与归并键同形 `fqdn#rtype#scope` | 记录类型、内外网、环境、TTL、负载算法、池、回退 IP、关联 VIP、部署设备列表、配置一致性 |
| `LoadBalancerService` | `LOAD_BALANCER_SERVICE` | `VIP#port`（IPv6 用 `#`，与前端 `types/lb.ts` 同约定） | VIP、端口、协议、环境、关联池、成员数、Profile / iRule、部署设备列表、状态、配置一致性 |

主表只放公共属性（`ci_id` / `ci_type` / `name` / `description` / `tags` / `monitor_status`），
专属字段一律留扩展表；两者一对一（`_CIExtension`，见上文「统一配置项体系（T1）」）。
`ci_id` 由主表生成、稳定不变，归一键只用来定位 / 去重，不作为主键。
实现位置：`apps/assets/models/soft_assets.py`（`DomainAsset` / `LoadBalancerService`），
由 `models/__init__.py` re-export。

### 归并链路

1. 数据源：`GtmWideip` / `LtmVirtualServer`（本地 F5 / A10）与 `AliyunLbListener`（云 SLB）及其从属的 `GtmPool` / `GtmVServer` / `LtmPoolMember` / `AliyunLbServerGroup` 等。
2. 按归并键分组、跨设备去重；同一键在各设备上取值不同时，沿用 `groups/common` 的
   `inconsistent` / `conflict_fields` 口径标注，取主机名序第一台的值。域名比较 `lb_mode` / `ttl`，
   服务比较 `protocol` / `status`；池名与 VIP 列表是并集，不判冲突。
   **域名的内外网判定**：WideIP 来源设备在「外网GTM」设备分组（组名在后台「系统配置」
   `NETOPS_EXTERNAL_GTM_GROUP` 可配，默认「外网GTM」）内即外网（`external`），其余内网（`internal`）；同一 fqdn+rtype 在
   内外网设备上各有一份配置时拆成两行。分组未建时全部按内网。
   **环境判定**（`environment`：`prod` 生产 / `test` 测试）：不设设备环境字段——本地来源
   （LTM / GTM 的设备配置文本）看来源设备的**安全区**，安全区名为运行级配置
   `NETOPS_TEST_SECURITY_ZONE`（默认「测试区」）即测试，其余（含未设安全区）都是生产；
   云 SLB 来源看实例的 `environment`，由采集账号的资源集（`IntegrationCredential.resource_set`，
   名称含「测试」或为 `test` 判测试，其余生产）在实例落库时写入（见 `handbook/integrations.md`）。
   同一资产的多处来源环境不一致时标 `environment` 冲突字段，环境取生产（只有全部来源都是测试才判测试）。
3. 增量 upsert 到 `ConfigurationItem` + 对应扩展表（写侧走共用内核 `core.bulk.sync_rows`：
   按行分片 → 读旧 → 内存字段比对 → 只写变化列，详见 handbook/ingest.md「批量同步内核」）；
   配置行不动不删。重复执行幂等：取值没变就不写，`ci_id` 始终不变。
4. 列表读主表 + `select_related` 扩展表，`StandardPagination` SQL 分页 → **换页零全量重算**；
   详情 / 展开才反查配置行作证据。
5. 触发有两路（共用同一把 PG 事务级咨询锁，不会并发写重）：
   - **自动**：配置解析 / 存储完成后调 `configs.refresh.request_soft_asset_sync`
     （后台新增快照的导入任务、阶段工作流的 storage 阶段、批量导入的「导入配置」阶段、
     `reparse` 命令收尾各一处）。刷新在**事务提交后**执行全量归并，同一事务多次请求
     只跑最后一次；失败只记日志，不影响配置入库。
   - **手动**：`python manage.py sync_soft_assets [--type all|domain|lb] [--dry-run]`
     全量重建（异常兜底 / 对账）。
   已消失的配置**不删除**对应资产（可能已有人工标注），需要时另行处理。

实现分两段（域拆分后）：**算**在 `apps/configs/services/softasset/build.py`（只读配置行，
产出 `SoftAssetDraft`，零写操作），**写**在 `apps/assets/services/softasset.py`
（`apply_soft_assets`：按 kind 交 `core.bulk.sync_rows`，`build_create` 钩子先批量建 CI
再挂扩展表，CI 名修正由 `convert` 钩子收集、末尾 `bulk_update`）；编排 `sync_soft_assets` /
`sync_domain_assets` / `sync_load_balancer_services` 与刷新入口、命令都在 configs
（`configs/services/softasset/sync.py`、`configs/refresh.py`、`configs/management/commands/`）。
依赖方向 `configs → assets`，assets 不认识 configs。

**字段映射要点**：

- 域名：`rtype` 是本组 WideIP 的记录类型（同 fqdn 不同 rtype 拆行）；`scope` 按来源设备
  分组判定（见上）；`environment` 按来源设备安全区判定（见上）；`ttl` / `fallback_ips` 取自关联 `GtmPool`；
  `vips` 沿 `pool.members` → `GtmVServer` 折算成 `地址#端口`。
- 服务：`environment` 本地来源按设备安全区、云监听按实例 `environment` 判定（见上）；
  `pools` 是各设备 `vs.pool` 与云监听关联服务器组名的并集；`members` 是各来源
  （本地关联池 `LtmPoolMember` / 云监听服务器组 `AliyunLbBackendServer`）成员地址的并集，
  元素为 `地址#端口`（与域名 `vips` 同口径），主备 / 云与本地同服务的重复成员按地址去重；
  `profiles` / `rules` 取并集。
- 云监听：VIP 取所属实例的服务地址，`cloud_instances` 记实例 ID；实例地址为空（未绑定
  公网）时跳过，与透明 VS 同口径。
- 无地址的透明 VS（`vs_address` 为空）跳过，不构成对外服务资产。

写入只由归并链路负责；人工只允许补登记 / 改标注，不直接改归并产出的配置字段。
域名 / LB 优先归并，其余软资产优先人工录入（见「资产分类边界」）。

### API 与契约测试

- `/api/assets/domain-assets/`：只读列表 / 详情。支持 `?search=`（`fqdn` / `ci_id` / `name`）、
  `?inconsistent=true|false`、`?scope=internal|external`、`?environment=prod|test`、`?device=<hostname>`、`?vip=<地址#端口>`、分页与排序。
- `/api/assets/load-balancer-services/`：只读列表 / 详情。支持 `?search=`（`asset_key` / `vip` / `port`）、
  `?inconsistent=`、`?environment=prod|test`、`?device=`、`?status=`、`?port=`、分页与排序。
- **只读**：`ReadOnlyModelViewSet`，写入只由 `sync_soft_assets` 负责（操作员 POST/PATCH/DELETE 均 405）。
- JSON 字段不能进 `search_fields`（PG 的 jsonb 不支持 `icontains`），设备 / VIP 用
  `devices__contains` / `vips__contains` 精确过滤。
- 契约测试锁住：归一键唯一、跨设备去重成一条、增量 upsert 幂等（重复解析不产生新资产）、
  扩展表不进 `ConfigBase.__subclasses__()`、列表只读。
- 证据链（2026-12 补齐原「待做」的详情展开）：`GET /api/configs/domain-assets/<pk>/evidence/`
  与 `GET /api/configs/load-balancer-services/<pk>/evidence/`。实现在 configs 域
  （`configs/services/asset_evidence.py`——assets 不许反向 import configs），按归一键反查配置行
  **全部参数**：域名 → WideIP / 池 / 成员 / GTM 虚拟服务器 / GTM 服务器；服务 → 虚拟服务器 /
  池 / 成员，云 SLB 附监听段（实例 / 监听 / 服务器组 / 后端）。成员解析复用 build.py 公开出来的
  `parse_member_entry` / `vserver_index`，与归并同一读法；前端资产页展开行懒加载。

状态：**进行中**（扩展表、归并链路、管理命令、只读列表 API、前端两页与信号自动刷新、
详情展开关联配置行（证据链）已实现；监控引用未做）。

### 存量资产登记（T4）

`Device` / `IPAddress` / `Subnet` 已经是成熟的资产表：复制字段会分叉，T6 union 又让「统一 CI」
名不副实。所以选择**登记**——原表零改动：

- 一条 `ConfigurationItem`（`ci_type` 对应 `device` / `ip_address` / `subnet`，`name` 取
  `hostname` / `ip_address` / `network`）+ 一条 `CIObjectLink(source_type, source_id → ci)`；
- `ci_id` 仍是不透明锚点：来源用 `(source_type, source_id)` 定位，**不给 CI 编 `DEV-123`**
  这类确定性 ID——类型与主键都不该进标识（T15 要把它写进 Zabbix 标签）；
- 命令：`python manage.py register_assets [--type all|device|ip|subnet] [--dry-run]`；
- 幂等：按映射 upsert；源记录改名只更新 `name`，`ci_id` 不变；批量 `bulk_create` /
  `bulk_update`，IPAM 万级也能一次跑完；并发用 PG 事务级咨询锁（键 `REGI`，与软资产的
  `SOFT` 分开）；bulk 路径绕过模型 `save()`，登记时显式补 `asset_kind`；
- **日常触发靠信号**（2026-12 起）：`assets/signals.py` 挂 `Device` 的 `post_save`
  （`dispatch_uid=device_register_ci`），admin / API / ORM / Excel 导入全入口自动登记
  （`ensure_ci_for_device` 幂等，改名同步 CI.name）；`raw=True`（loaddata）跳过；
  `bulk_create` / `bulk_update` 不发信号——`register_assets` 命令与 admin action
  「登记选中设备进 CI」是对账兜底；
- 生命周期：源记录删除后 CI **不删**（与软资产「配置消失不删资产」同策略）；需要清理时另做；
- 映射表不继承 `ConfigBase`，`purge_configs` 不会清掉台账；`ci_type` 与 `source_type`
  不一致时 `save()` 抛 `ValueError`（与 `_CIExtension` 同一道防线）。

实现：`apps/assets/models/registry.py`、`apps/assets/services/registry.py`、
`apps/assets/management/commands/register_assets.py`，迁移 `0035_ci_object_link`。

## 云资源缓存（`models/cloud.py`）

阿里云 VPC / VSwitch / 路由表的本地副本（`AliyunVPC` / `AliyunVSwitch` /
`AliyunVRouterTable`，2026-11-25 起分批迁入）。云 API 有配额与延迟，分析 / 展示链路
直接打云 API 既慢又容易限流；缓存表让「读」变成纯本地查询，拉取变成显式的同步动作。

- **外部事实的副本**：可整表重建、**不挂源表外键**——与人工维护的台账区别对待。
- **为什么在 assets**：VPC ⊃ VSwitch ⊃ 路由表 ⊃ ECS 与 IPAM / 软资产是同一张资产图上的节点，
  同域才能与 `ConfigurationItem` 做跨类型关联。
- **写入权归 assets**（见 `design/layering.md`「跨域写入」）。
- **路由表**：`AliyunVRouterTable` 一张表装系统 / 自定义路由表，条目内嵌在 `routes` JSON
  （目标网段、条目类型、下一跳类型 / ID / 地址、状态），与 `AliyunVSwitch.route_table` 同一取舍。
  命令 `python manage.py sync_aliyun vpc [--account] [--prune] [--dry-run]`；只读接口
  `/api/assets/aliyun-vpcs/`、`aliyun-vswitches/`、`aliyun-route-tables/`，
  前端页 `/asset/cloud-network`（路由表为主，交换机同页）。
- 阿里云通道在 `core/integrations/aliyun/`，见 [`integrations.md`](integrations.md)「阿里云通道」。
- **负载均衡不在这一组**：实例 / 监听 / 服务器组 / 后端是配置行，归 configs，见下节。

## 云平台 SLB（`configs/models/cloud_lb.py`）

云负载均衡按本地 SLB 的结构建模，八张表（`account` 是采集来源账号，复合键 ``云/账号``）：

| 表 | 对应本地模型 | 关键字段 |
|---|---|---|
| `AliyunLoadBalancer` | `Device`（云侧的「设备」，但**没有** `Device` 行） | 实例 ID（唯一键 = account + ID）、采集账号 + 资源集（`resource_set`）、环境（`environment`：由资源集判定）、服务地址、VPC / 交换机、地域、状态 |
| `AliyunLbListener` | `LtmVirtualServer` | 前端端口 + 协议（唯一）、状态、后端端口、关联服务器组（含冗余 `server_group_name`） |
| `AliyunProtocol` | `LtmProfile` | 1:1 监听：调度、健康检查、会话保持 / Cookie、各类超时、Gzip / XForwardedFor / HTTP2、TLS 策略 / 证书 / ACL 绑定 |
| `AliyunProfile` | `LtmProfile`（对象本身） | 账号级修饰对象，`profile_type`：`acl` / `server_certificate` + `payload` JSON |
| `AliyunLbServerGroup` | `LtmPool` | 组 ID（全局唯一）、`group_type`：`vserver` / `master_slave` |
| `AliyunLbBackendServer` | `LtmPoolMember` | 后端 ID / 地址 / 端口、权重、`is_backup`（主备组的备机）、`health_status`（运行态探测，空=未采到） |
| `AliyunLbRule` | `LtmPoolMember` 展开行 | 七层转发规则：`rule_id`（全局唯一）、监听端口 / 协议、域名 / 路径、目标服务器组 ID |
| `AliyunLbDefaultBackend` | `LtmPoolMember` | 实例**默认后端服务器组**（`DescribeLoadBalancerAttribute` 的 `BackendServers`），没挂组的监听直接打这组成员 |

几条约定：

- **不继承 `ConfigBase`**：`ConfigBase.device` 指向 `assets.Device`，云负载均衡没有设备行。
  代价是 `purge_configs` 按 `ConfigBase.__subclasses__()` 枚举时不会清这些表——它们靠
  `--prune` 同步清理（契约测试锁住「不继承」）。
- **监听拆成「身份 + 协议参数」两张表**：阿里云没有独立的「协议」资源，协议是监听的属性；
  `AliyunLbListener` 只存身份与关联，其余参数进 1:1 的 `AliyunProtocol`。这样「所有 HTTPS
  监听用了哪个 TLS 策略」这类查询不必扫监听表，也不会让监听表无限加列。
- **`AliyunProfile` 是账号级清单**：ACL / 服务器证书按「一朵云 × 一条凭证」采集，可跨实例复用，不挂实例；唯一键 = (account, profile_id)。
- **监听冗余 `server_group_name`**：列表页要展示组名，不冗余就变成逐行查组表。
- **主备服务器组**：阿里云与普通组是两个接口（`DescribeMasterSlaveServerGroups` vs
  `DescribeVServerGroups`），采集侧合并、`group_type` 区分；主 / 备靠 `is_backup`。
- **同步链路（2026-12 重写，按「要不要参数」拆任务）**：beat 投入口 `ingest.sync_aliyun_slb`
  只拆发——逐云逐账号投**账号级无参数清单任务**（实例 / 监听 / 证书 / ACL，一次翻页拉全存库）；
  需要参数的再逐个采集——服务器组清单、实例默认后端、后端健康状态与七层转发规则逐实例
  （`LoadBalancerId`）、组后端逐组（组 ID）、监听协议参数逐监听（实例 + 端口）。健康状态按
  「后端标识:后端端口」更新**已存在的**后端行（先到时后端行未落则丢弃，下轮补齐），同一后端
  挂多个监听记最差状态；规则先删后建、只存目标组 ID。监听清单虽无参数，但身份行挂在实例行上，由
  实例列表任务落库后续投（实例行缺失的监听跳过，下轮补齐）。落库在
  `configs/services/cloud_lb.py` 的 `apply_aliyun_*`（写入权归 configs），与任务一一对应；
  链内任务成功不建 Task、失败补失败记录（每任务独立 task_type，断链下轮补齐）；软资产刷新
  挂在实例 / 监听清单落库后（协议参数、组后端与运行态不影响 VIP 汇流）。命令 `python manage.py sync_aliyun slb [--account 云/账号] [--prune] [--dry-run]`：
  `--prune` 按**账号范围**删（不会跨账号误删），默认关闭。
- **软资产汇流**：监听按所属实例的服务地址折算成 `VIP#port`，与本地 F5 / A10 的
  `LtmVirtualServer` 在同一套归并里合并；`LoadBalancerService.cloud_instances` 记云实例 ID，
  `devices` 只记本地设备主机名（两个字段分开，避免把云实例当设备展示）。归并环境取实例的
  `environment`（实例落库时由采集账号的资源集判定写入：名称含「测试」或为 `test` 判测试，
  其余生产；带 `resource_set` 一起落库便于核对，存量未重新同步的行默认生产）。
- **只读接口**：`/api/configs/aliyun-load-balancers/`、`aliyun-lb-listeners/`、
  `aliyun-protocols/`、`aliyun-profiles/`、`aliyun-lb-server-groups/`、
  `aliyun-lb-backend-servers/`、`aliyun-lb-default-backends/`（写入只由同步链负责）。
- **前端页** `/config/cloud-lb`：实例是主表（含来源账号列），展开行按实例懒加载
  「监听 + 协议参数」与「服务器组 + 后端」；修饰对象是账号级清单，放页底独立表（含来源账号列）。
  展开时才拉详情，避免整页 N+1。

## API 视图（`api/views.py`）

- **堆叠组备机没有自己的配置记录**，查询统一回退到组内主设备（`resolve_config_owner`）。
- **M2M 展示字段一次取回**：策略列表要展示源/目的地址（`AddressBook`）与端口
  （`Service`），视图侧 `prefetch_related` 三个 M2M，序列化器再给格式化好的字符串，
  前端表格列不必逐条展开——否则逐行查询是 N+1。
- 列表接口的搜索/排序/分页是全局默认（`netops/settings/base.py` 的 `REST_FRAMEWORK`），
  各 ViewSet 只声明 `search_fields` / `ordering_fields`。

## Admin（`admin.py`）

全库约 500 台设备，所以：

- 外键过滤器一律 `RelatedOnly`——只列「库里实际出现过」的对象，下拉不混入从未被引用的行；
  表单侧统一 `autocomplete`（可搜索），不用裸 select；
- **大 JSON / 敏感字段不进列表**（`config_json`、`vlans`、`community`、`profiles`、
  `raw`、`pools`、`members`、`graph_data`），列表页只放扫读需要的列，详情页看全量；
- 列表过滤补齐了审计高频维度（`device_type`、`action`、`status`、`protocol`、`arp_type`）；
  `translated_*` 指向整张地址簿/服务表（下拉动辄上千项），所以改用有限取值的 `nat_type`，
  按具体地址找规则走搜索。

## 序列化器（`serializers/`）

- `base.py` 的 `@model(model=...)` 只注入 `Meta`：`fields="__all__"`、`id` 只读。子类自己
  定义 `Meta` 就完全尊重（列表页要精简大 JSON 时在类体里写）；判断用 `cls.__dict__` 而不是
  `hasattr`，避免把父类继承来的 `Meta` 当成子类的。
- 两个基类：`ParentClass` 给没有 `device` 外键的模型；`DeviceRelatedSerializer` 给有 `device`
  的模型，统一提供 `device_hostname` 展示字段。判断依据是 `hasattr(model, "device")`，**不看
  是否继承 `ConfigBase`**（`Vlan` / `ArpMac` 有 device 字段但不继承）；继承错基类会在类定义
  时直接 `TypeError`——否则 `source="device.hostname"` 带 `default` 会静默返回空串。
- 展示字段（`*_name` / `*_count` / `*_display`）只写在各自序列化器里；MCP 工具按序列化器
  口径取字段，所以 `*_display` 不能省（否则 `list_records` 里只剩 `ha` 这种内部值）。

## Excel 导入 → 归 ingest

Excel 批量导入（导入器 `ingest/device_import.py` + 接口 `ingest/api/imports.py`）已随域拆分
迁到 **ingest**：它最后一步要写 Git 配置仓库、投递采集链，留在 assets 会形成
`assets → ingest` 的反向依赖。**落库目标仍是本域模型**（Device / DeviceGroup / Cabinet /
DeviceConfig 等），方向是 `ingest → assets` ✓。URL 是 `/api/ingest/import-devices/`、
name 是 `import-devices`（接口与导入器同域，不再借用 assets 前缀）。

细节见 [`ingest.md`](ingest.md)「Excel 批量导入」。
