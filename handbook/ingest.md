# ingest：配置采集 → 解析 → 入库

输入是 Git 配置仓库里的设备配置原文，输出是 assets 里的资产行。
真正的实现在 `pipeline.py`（解析入库）与 `tasks/` 包（阶段任务壳）里：触发点显式写在创建点
与阶段 handler 中，不再通过模型信号隐式触发。

## 三条链

| 链 | 入口 | 任务 | 说明 |
|----|------|------|------|
| 阶段式工作流 | `/api/core/tasks/` → `core.tasks.create_task` | `run_collection_stage` → `run_parsing_stage` → `run_storage_stage` | 设备维度的采集/解析/存储，进度落在 `core.Stage` |
| 配置导入 | `ingest.device_import._import_configs` → `workflow.submit_config_job` | `run_config_parse_stage` → `run_config_storage_stage`（两阶段，建 `core.Task`） | Excel 里的配置文件批量导入，每份配置一条任务，复用 `pipeline` |
| 访问流重建 | `PolicySaver` 保存成功后 `configs.trigger.request_rebuild`（建 `core.Task`） | `analysis.run_access_flow_rebuild_stage`（单阶段，`access_flow` 队列） | 见 [`analysis.md`](analysis.md) |

配置导入是**按份建任务**：`submit_config_job` 调 `core.tasks.create_task("import_config", params={"config_id": ...})`。
阶段按「中间产物是否需要落库」切分：`config_parse` 读 Git、解析并写回 `config_json`（落库即阶段结束），
`config_storage` 再读这份 `config_json` 分发给 Saver。跳过（堆叠备机 / Git 无配置 / 无解析器）时
解析阶段写 success + `output_data.skipped`，`advance_stage` 直接收尾任务、不再投入库阶段。
任务页能看两步进度、能取消，失败原因落在 `Stage.error_message`。

## 阶段推进与取消

**通用任务控制在 core**：建任务 / 投递阶段 / 取消是 `core.tasks` 的
`create_task` / `dispatch` / `cancel`，那三个函数不认识任何业务词汇——任务类型到
「第一个阶段是什么」的映射、以及阶段名到 celery 任务的映射，都由本域在
`ingest/apps.py` 的 `ready()` 里登记进 `core.tasktypes` 注册表。
`core.Task.task_type` / `core.Stage.stage_type` 因此是**自由字符串**（不带 `choices`）：
词表一旦写进迁移，就会与运行时注册永久漂移；显示名一律由注册表反查。
机制本身（注册表 API、字段语义、新增任务类型要改哪几处）见
[`tasks.md`](tasks.md)，本节只讲 ingest 这条链怎么用它。

**任务的作用目标是软引用**：`Task.target_type` + `target_id` + `target_label`，core 侧
没有 `device` 外键。设备由 assets 在 `ready()` 里注册（`register_target_type("device", …,
feeds_device_fields=True)`），阶段任务要拿设备时走 `ingest/tasks/staging.py` 的 `_task_device(task)`
（按 `target_id` 反查，设备已删则返回 `None`）。API 的 `device` / `device_hostname`
两个历史字段由 `Task` 的兼容 property 提供，前端零改动。
「下一个阶段是什么」是链路知识，留在这里。

阶段 handler 写完状态（`ingest/tasks/staging.py` 的 `_update_stage_status`）后交给 core 的
`update_stage_status` 收尾，本域的 `_NEXT_STAGE = {"collection": "parsing", "parsing": "storage",
"config_parse": "config_storage"}` 作为映射传入（core 不认识链路）：
`storage` / `config_storage` 成功即整条任务完成（写 `status=success` + `completed_at`）。

- **阶段失败必须收尾 Task**：否则任务永远挂在「运行中」，前端只看到一个不动的进度，
  失败原因只留在 Stage 上。
- **取消的语义**：`core.tasks.cancel` 里的 `revoke(terminate=True)` 只是尽力而为
  （要求 worker 在线、broker 可达）。**真正保证链条停下的是 `core.tasks.advance_stage` 里的
  「`task.status == "cancelled"` 就不再推进」**——即使撤不掉正在跑的那一次，
  它也会在下一个阶段边界停住。它同时避免 storage 完成后把 cancelled 改回 success。
- **直写 Stage 不会推进**：只有走 `_update_stage_status` 的阶段 handler 才触发联动；
  管理命令 / 脚本要自己调 `core.tasks.advance_stage`，不要再挂 `post_save` 接收器。

## DeviceConfig 的处理入口

新配置快照**不会**因为 `save()` 自动解析。生产入口只有两处，都在事务提交后建「导入配置」任务：

- **后台新增**（`configs/admin.py` 的 `save_model`）→ `configs.hooks.ingest_new_device_config`
  → ingest 注册的 `workflow.schedule_config_job`：`transaction.on_commit` 后建任务
  （admin 的保存包在事务里，提交前投递 worker 读不到新行）。`configs` 不许 import `ingest`，
  钩子实现在 `ingest/apps.py` 的 `ready()` 里注册。
- **批量导入**（`_import_configs`）→ `workflow.submit_config_job` 按份建任务：解析阶段写
  `config_json`，入库阶段再读它分发 Saver。

两类入口都立即返回，解析入库与软资产刷新都在 worker 完成；失败在任务页可见、可重试。

`pipeline.py` 单独成文件（而不是塞进模型或阶段 handler）有两个原因：重跑时不必伪造 `created` 标志；
失败原因能作为返回值带出来，由调用方决定报错方式（后台只记日志，批量重跑需要知道是哪台设备、
哪个 key 失败）。`manage.py reparse` 与管理命令共用这一份逻辑，`force_parse=True`
表示忽略已有 `config_json` 重新解析（改了 TTP 模板、或补上设备厂商/型号之后需要）。

**堆叠组备机不解析**：`config_owner.resolve_config_owner` 把配置归属判给主设备，
备机的流水线直接把原因写进 `PipelineResult.skipped` 返回。

## 配置入库后刷新软资产（T4）

配置行变化会影响派生资产（域名 / 负载均衡服务），四条入库路径在完成后都会调用
`configs.refresh.request_soft_asset_sync`：后台新增快照的导入任务、阶段工作流的
`run_storage_stage`、配置导入的 `run_config_storage_stage`、`reparse` 命令收尾（并行子进程里
不发，父进程统一发一次）。实际归并在**事务提交后**执行全量归并，同一事务只跑最后一次；
细节见 [`assets.md`](assets.md)「软资产归并（T4）」。刷新入口住在 configs（语义是「配置行变了」），
ingest 调用它是 `ingest → configs`，方向合法。

## Saver 分组规则

`registry.get_savers_for_config` 返回的是 `[(keys, saver)]`，`keys` 是**一个列表**：
一个 Saver 可能注册多个 key（`PolicySaver` 覆盖 `policies` / `acl` / `rules`）。
按 key 逐个返回会让调用方只能把第一个键的数据传进去，Saver 内部 `a or b or c` 的
短路链会把其余键的数据静默丢弃。

`registry.build_saver_payloads` 是唯一的 payload 组装口，调用方不要自己拼：

- 命中同一 Saver 的多个 key 一起传，且只传有值的键；
- 这条规则原先在 `pipeline._dispatch_savers` 与两个 Celery 存储任务里各写了一遍，
  其中 `run_storage_stage` 把 `keys`（列表）当成单个 key 用，
  `parsed_data.get(["policies", "acl"])` 直接抛 `TypeError: unhashable type`，
  凡是匹配到 Saver 的设备都存不进去。收敛到一处，避免再各写一份；
- **被引用的维表先写**：`ServiceSaver` 排在最前（pk 稳定后 Policy 才挂 M2M）。
  同批全量解析下 `PolicySaver._replace_m2m` 按最新 ids 全量重建关联；反序
  （Policy 先建关联、Service 后删改端口行）会让级联删除打断关联且无人重建。
  排序只固定 Service 的相对位置，其余保持注册顺序。

## 解析产出归一（`mapping.py`）

不同厂商/类型的解析器对**同一语义**给出的结构并不一致：

- **键级差异**：H3C 产出 `vpn_instances`、Cisco 产出 `acl`、Hillstone 产出
  `rules` / `addresses`——语义上分别是 vrfs / policies / address_books；
- **字段级差异**：Maipu / Ruijie 的静态路由用 `subnet_mask`，其余用 `mask`；
  Hillstone 的 `rule_id` / `rule_name`、Cisco 的 `acl_name` 对不上
  `PolicySaver` 期望的 `policy_id` / `name`。

两类差异收敛成声明式字典（`KEY_ALIASES` / `FIELD_ALIASES`），由
`BaseSaver.save` 在入口统一归一（键先归一、记录字段再归一），子类 `_save` 只读规范字段。

分层约定（越界即混层）：

1. **键级 / 字段级结构归一** → 声明表；
2. **值语义转换**（permit→allow、enable/disable→bool、route→layer3）→ 留在 Saver：
   那是业务规则，不是结构改名，混进声明表会被误读成「字段同义」；
3. **结构级差异**（SNMP 的 community / target_hosts 两种形态、Hillstone 扁平地址拆
   AddressBook）→ 留在 Saver：需要遍历/拼接，声明表表达不了。

声明表**不带厂商维度**：同一规范键下的字段同义性是「键的字段字典」级别的事实
（`static_routes` 下 `subnet_mask` 恒等于 `mask`，无论谁产出），按厂商拆反而会让
无型号的 device（测试里常见）归一失败。真出现「同名字段在不同厂商下含义不同」时，
再给 `FIELD_ALIASES` 加厂商维度。

两条死别名约定：源键必须有真实生产者（模板顶层 group），目标键必须有 Saver 消费，
由 `tests/ingest/test_mapping.py` 守。

`_merge` 对同义键的两份产出做**记录拼接**而不是字段合并：TTP 单条命中给 dict，
dict 与 dict 合并字段会把两条独立规则揉成一条；消费方本就要兼容 dict / list。

## 任务失败必须向上抛

任务壳里每个阶段都在 `except` 里回写 Stage/Task 状态后 `raise`：
不抛会让 Celery 把失败任务记成 `SUCCESS`，`AsyncResult` / Flower 的失败告警与重试
全部失效。

## Saver 基类（`configs/savers/base.py`）

`BaseSaver.save` 是模板方法：先 `configs.mapping.normalize_config` 归一键与字段，
再交给子类 `_save`。归一放在这一口而不是 pipeline，是为了让**绕过分发直调 `save`**
的调用方（命令重跑、测试）拿到同样的规范结构。

`device_types` / `keys` / `model_paths` 三个类属性即注册契约：
`keys` 是消费的**原始**产出键（含别名），注册表按原始键分组，保证解析产出的每个键
都有消费方；`model_paths` 是写入模型的点路径（首个是主模型），接口清单与契约测试用它
回答「这个关键字最终进哪些表」。

### 为什么批量写

`upsert` 走序列化器（`partial=True` + 把 `device` 放进 payload——带
`unique_together(device, ...)` 的模型，DRF 的 `UniqueTogetherValidator` 在 create 时
会强制要求这些字段，仅靠 `save(device=device)` 注入过不了校验）。

`bulk_upsert` 走共用内核 `core.bulk.sync_rows`（见下节「批量同步内核」），把「每行一次
SELECT + 一次 INSERT/UPDATE」压成「按片一次读旧 + 一次 bulk_create / 一次 bulk_update」。
理由是本机的 Postgres 跑在容器里、经宿主机端口映射，**每跳往返约 0.95 ms**，语句条数
就是主要成本——逐行写时一次导入能发出上万条 SQL；实测 `PolicySaver` 平均 19.8 条
SQL/行、`LBPoolSaver` 10 条/行。

配套约定：

- 给了 `serializer_cls` 就逐行走序列化器校验，**保证 views 与 savers 共用同一套字段
  规则**；不给就直接落库（原本就用原生 ORM 的 Saver）；
- **不支持 M2M**：带 M2M 的模型（`Policy` / `NatRule`）关联表由调用方自己写；
- 同批同键按顺序后者覆盖（与逐条 upsert 一致），不去重会直接撞唯一约束；
- `updated` 只计**值真正变化**的行：与旧行逐字段比对，值未变的行不写也不计数；
  `bulk_update` 只带变化列（`auto_now` 的 `updated_at` 由内核填）。

### 配置变更记录（`ConfigChange`，2026-12）

`configs.models.ConfigChange` 记老设备**差异更新**时的行级变更：`device` / `model`
（模型类名）/ `object_key`（自然键串如 `vid=10`）/ `action`（`create` / `update` /
`delete`）/ `changes`（`{field: {"old": ..., "new": ...}}`；新增行记 `old=None`，
删除行记 `new=None`）/ `created_at`。

- 写入口：`sync_rows` 的 `on_change` 回调（事件在每片写库后同事务回调）；只有
  `BaseSaver.bulk_upsert` 在 `configs.changelog.is_recording()` 为真时传入
  `make_change_recorder`，`ingest` 写库与软资产归并不传。
- 开关：`ingest.pipeline` 用 `record_config_changes(enabled)` 上下文包住整次 Saver 分发；
  `apply_device_config` / `persist_parsed_config` 的 `record_changes=None` 时按
  `is_first_ingest(device)`（`ConfigBase` 25 张表全空 = 新设备首次录入）自动判定；
  `run_config_pipeline`（`reparse` 全量重建）默认 `record_changes=False`。
- 删除事件由 `BaseSaver.prune_missing` 在删行前收集（旧值快照），同样受
  `record_config_changes` 开关控制；见下节「配置保存的差量删除」。

### 配置保存的差量删除（2026-12）

配置即权威：各 Saver 收到完整配置段时，对账删除该设备范围内本次键集合之外的旧行
（`bulk_upsert(prune=True)` / 显式调用 `prune_missing`）：

- **范围**默认按 `device`；`RouteSaver` 只对账 `default` VRF；`VrfSaver` 保留
  `default`（`RouteSaver` 隐式建）；`AddressBookSaver` 分三路（父地址簿、带父级的
  子行、无父级的单条地址）——被删掉的引用地址由后续 `PolicySaver` / `NatRuleSaver`
  重建（`build_saver_payloads` 的优先级保证顺序：Service → AddressBook → Policy → 其余）。
- `LtmPoolMember` 无独立自然键，按 `(pool_name, name, port)` 设备级差量
  （不再按 touched pool 先清后建）。
- **配置段整个缺失不删**：`config_json` 里没有该 key（或值为空）时 Saver 不会被分发，
  对应旧行保留（避免模板无产出 / 解析失败时误删）。`bulk_upsert(prune=True)` 在
  `rows` 为空时不删；子表清空（如所有 virtual 都不再引用 profile）由 Saver 显式调
  `prune_missing`。
- 删除同样受变更记录开关约束（老设备差异更新记 `ConfigChange` 的 `delete`，
  新设备首次 / `reparse` 不记）。
- 软资产归并的「配置消失不删资产」不变（那是资产层的人工标注保护，与本层对账删除无关）。

### 批量同步内核（`core/bulk.py`，2026-12）

「分片 → 读旧 → 内存比对 → 只写差异」抽成 `core.bulk.sync_rows`，配置保存
（`BaseSaver.bulk_upsert`）、`ingest.services.bulk.bulk_upsert`（大屏写库 / 巡检日统计）
与软资产归并（`assets.services.softasset.apply_soft_assets`）共用：按行分片
（默认 `SHARD_SIZE=500`，每片一个事务；按片内键集用 `key__in` 超集读旧、内存按完整键
精确匹配）→ 逐字段比对 → 新建 `bulk_create`、变化行只 `bulk_update` 变化列。返回
`(created, updated, unchanged)`。软资产的新建行要先建 `ConfigurationItem`，用
`build_create` 钩子接管；CI 名修正放 `select_related=("ci",)` + `convert` 钩子。

**访问流重建**是关系集合 diff（删多余 + 插缺失、策略边界分片、签名切换、指纹捷径），
不套这个内核，保留专用实现。

### 名字清理为什么在 Python 侧

F5 配置里对象名普遍带 `/Common/` 分区前缀，库里存末段（`_leaf`），关联也依赖两边写法
一致。清理不放在 TTP 模板里：模板函数做不了整串替换——`replaceall` 是逐字符语义，
`re()` 又只认 `<vars>` 里声明的名字、且是「从行里抓取」的匹配函数，链在 `strip('"')`
之后拿不到标量。

### 启停状态双轨

`status_enabled(item, *legacy_keys)` 是新旧形态并存期的统一入口：新形态是模板统一后
的 `enabled` int 0/1；旧/手工形态是 `status` / `rule_status` / `pool_status` /
`member_status` 等 str（`enabled/disabled`、`enable/disable`）。都没有时用 `default`，
给手工 payload 兜底。

## 负载均衡 Saver 的约定（`configs/savers/lb.py`）

- **`virtuals` 里的 profiles / rules / persist 是设备级清单**（`LtmProfile` /
  `LtmIRule` / `LtmPersist` 没有指向 virtual server 的外键），所以在
  `LBVirtualServerSaver` 里一并落库，来源记进 `raw`；同名被多个 virtual 引用时只留
  一条（后来者覆盖，与逐条 upsert 一致）；
- **`LtmPoolMember` 没有独立自然键**，只能「先清后建」；清理范围按「设备 + 池名」圈定
  ——只按 `pool_name` 全局匹配会误删其他设备上同名池的成员。池在配置里出现过就以配置
  为准（成员清空也要删旧记录）；
- **显式 0 必须留住**（`pool_order=0`、`member ratio=0` 都是合法值），只有 `None` 才兜底；
  早期写成 `x or 1` 会把 `ratio=0` 静默改成 1；
- `GtmPool.fallback_ip` 是 `GenericIPAddressField`，空串会被序列化器判非法，所以只在
  有值时才放进 payload。

`virtuals` 里 profiles / rules / persist 的实测三种形态（TTP 单条命中给 dict 而不是 list）：

```python
profiles -> [{"name": "/Common/http"}, ...]
rules    -> {"name": ["/Common/irule_redirect"]}
persist  -> {"name": "/Common/cookie"}
```

## A10 SLB Saver（`configs/savers/a10_lb.py`）

A10 与 F5 共享同一套 `Ltm*` 模型，但配置语义不同。两个 Saver 各消费 A10 自己的顶层键
（`service_groups` / `virtual_server`），不与 F5 的 `pools` / `virtuals` 冲突：

**service-group → LtmPool / LtmPoolMember**（`A10ServiceGroupSaver`）：

- `service-group` ≈ F5 `pool`：`name`→`name`、`method`→`mode`、`monitor`→`monitors`
  （A10 模板无 health-check 行时 monitor 默认产出字符串 `"None"`，Saver 过滤掉）；
- A10 成员直接写 `address:port`，没有 F5 的 node 名，所以 `LtmPoolMember.name` 用地址
  充当成员名、`address` 列原样落地址——path_tracer 拿 `address` 做下一跳匹配，不受影响。

**virtual-server → LtmVirtualServer / LtmProfile / LtmPersist**（`A10VirtualServerSaver`）：

- A10 一个 `virtual-server` 是「一个 VIP 地址 + 多个 port 的 virtual-service」，而 F5
  一个 `ltm virtual` 只有一个 destination（address:port）——所以 A10 的「virtual-server +
  virtual-service」组合才对应一行 `LtmVirtualServer`，`name` 用 `{vs_name}:{port}` 保证
  唯一（唯一键 `(device, name)`）；
- 字段映射：`address`→`vs_address`、`port`→`vs_port`、`protocol`→`protocol`、
  `enabled`→`status`、`service-group`→`pool`、source-nat 的 `snat_type`/`snat_pool`→
  `snat_type`/`snat_pool`；
- `template http` / `template client-ssl` → `LtmProfile`（`type` 是模板里的固定词
  http / client-ssl，不是从名字推导）；`template persist` → `LtmPersist`（`type` =
  `persist_type`、`name` = `persist_name`）；
- `servers`（slb server 节点清单）没有对应 `Ltm*` 模型，与 F5 `nodes` 一样保持「产出
  无消费」，落在 `KNOWN_UNCONSUMED_PRODUCTS`。

## 防火墙 Saver 的映射约定（`configs/savers/firewall.py`）

### AddressBookSaver

hillstone 模板用动态组名 `addresses.{{ address_name }}`，产出形如：

```python
{"addresses": {"office": {"ip": ["10.0.0.0/24"]}, "web": {"host": ["1.1.1.1"], "range": [["3.3.3.1", "3.3.3.10"]]}}}
```

**地址簿名在字典的键上、不在记录体里**，所以父记录按字典键建
（`address_type="addressbook"`），各地址条目作为 `parent` 指向它的子记录。
父记录刚批量写完就一次把 pk 取回来（早期版本每本书都要再 `filter().first()` 查一次）。

尚未落库的内容：`address "其他地址簿"` 这种地址簿引用，模型没有对应字段，
只能记进 `description`。

### NatRuleSaver

`cisco_fw.ttp` 的 nat group 产出的是 ASA 的「object network + nat static」结构，
与 `NatRule` 模型不是一一对应：

| 模型字段 | 来源 |
|----------|------|
| `name` | `network_name` |
| `order` | 产出列表序号（模型上是 `unique(device, order)`，故用它做 upsert 键） |
| `nat_type` | 固定 `dnat`：`nat (inside,outside) static` 是入向目的地址转换 |
| `source_addresses` | `host_ip`，先落成 AddressBook 再关联 |
| `translated_destination` | `public_ip`，同样先落成 AddressBook（`get_or_create`，同名地址簿可能是人工维护的，不擅自改它的地址） |
| `description` | `nat (inside,outside)` 的接口对 |
| `services` | 留空：cisco 的 nat group 给不出任何服务信息 |

配置里没写的维度（目标地址、服务）在库里就是空的，这也是这三个 M2M 改成
`blank=True` 的原因。

### ServiceSaver

一个 service 块的多行（`tcp 22` / `udp 53`）是同一个名字下的多个端口定义，
**逐行落库、不合并**（合并会把多协议压进一条 protocol/port，udp 语义丢失、
port 变成 `"22,53"` 脏值——2026-09 修复）。落库方式是**自然键差量**而不是
「先清后建」：在的行原样复用（pk 稳定 → 策略 M2M 不被级联打断），只建缺失、删多余；
多余行 = 配置里真删掉的端口行，其关联靠 `PolicySaver` 同批 `_replace_m2m` 全量重建，
顺序由 `build_saver_payloads` 保证 ServiceSaver 先跑。

`_entries` 兼容三种形态（结构级差异，按分层约定留在 Saver）：

1. 平铺单条 `{name: ..., protocol: ...}`——手工喂入 / 普通组单条命中；
2. 动态字典 `{服务名: 内容}`——hillstone 动态组名 `services.{{ service_name }}`，
   内容单行给 dict、多行给 list（TTP 单/多条规则）；
3. 旧的带星列表 `[{服务名: 内容}, ...]`——去星前的存量 `config_json` 兜底。

src 行单独成行：`port` 照落端口值、`description` 标注 `src: ...` 保留源端口语义
（表里没有独立的源端口字段）。

### PolicySaver

三种原始键（`policies` / `acl`(cisco) / `rules`(hillstone)）与字段差异已在
`BaseSaver.save` 入口由 `configs.mapping` 归一，Saver 内部只处理**值语义**与
hillstone 的结构级特征。

hillstone 的地址按来源分列：

- `-ip`：带 `/` 是子网（顺带拆出 `ip_netmask`），不带是主机；
- `-addr`：**地址簿引用**，按名字取用；地址簿不存在时先建占位记录，内容留给
  AddressBookSaver 去填；
- `-range`：`"起始 结束"` 形式，拆成 `ip_start` / `ip_end`；
- `-host`：主机地址。

两条容易改坏的约束：

- **服务只按名字定位、协议未知时先记 `any`**，且不能用 `bulk_upsert`：它会用 payload
  覆盖已有记录，把 ServiceSaver 填好的 protocol 冲成 `any`。同名允许多行端口定义，
  所以 `name → [pk...]`（引用一个服务名 = 挂它的全部端口行），不能用 `name → 单 pk`。
  占位行带 `placeholder=True`：内置（预定义）服务、服务组在配置里没有定义段、ServiceSaver
  补不出——**服务名本身就是解析依据**（访问流展开以名字为键，见 handbook/analysis.md
  的 `service_name` 键位），不按名字臆测协议端口；配置里出现定义段时由 ServiceSaver
  按自然键差量替换占位行（命中占位键时顺带清掉标记）。
- **计数只上报策略本身**：地址簿与服务的账由各自的 Saver 报，这里再计一遍会让
  流水线汇总重复。

`_replace_m2m` 直接写 through 表（逐条 `m2m.set()` 每个策略要发 3 条左右语句），
用 `attname` 而不是字段名——字段名描述符只接受模型实例，传 pk 会报
`must be a Policy instance`。

## 已注册解析器与 Saver

`@ParserFactory.register` 注册的解析器（`(vendor, device_type)`）：

```
A10/slb、Cisco/firewall、F5/gslb、F5/slb、H3C/switch、H3C/router、
Hillstone/firewall、Huawei/switch、Maipu/switch、Ruijie/switch
```

Saver 实现（`configs/savers/`）：InterfaceSaver、VrfSaver、RouteSaver、VlanSaver、SnmpConfigSaver、
LBVirtualServerSaver、LBPoolSaver、LBSnatSaver、GTMWideipSaver、GtmDatacenterSaver、
GtmServerSaver、GtmPoolSaver、A10ServiceGroupSaver、A10VirtualServerSaver、AddressBookSaver、
ServiceSaver、PolicySaver、DeviceAccountSaver、NatRuleSaver。

其中 Route / Vlan / SnmpConfig / Policy / GTM 三个 / DeviceAccount / AddressBook / NatRule /
LtmProfile / LtmIRule / LtmPersist 走「Saver 调用序列化器」路径（`BaseSaver.upsert`），
其余仍是原生 ORM，待逐步迁移。`LBVirtualServerSaver` 除虚拟服务器外还负责同一份 `virtuals`
产出里嵌套的 `LtmProfile` / `LtmIRule` / `LtmPersist`（设备级清单，没有指向 virtual server
的外键）；`GtmServerSaver` 同理兼写 `GtmVServer`。

`ConfigBase` 下有 24 个子模型，其中 22 个已配 Saver。几个需要留意的点：

- `Vlan` / `Route` / `SnmpConfig` / `NtpConfig` / `SyslogConfig` 原为裸 `models.Model`，已改为
  继承 `ConfigBase`（migration `0023` / `0024`）。代价与收益：`SnmpConfig` / `NtpConfig` /
  `SyslogConfig` 的 `device` 由一对一变成外键（1:1 → 1:N），各自重复声明的
  `created_at` / `updated_at` 与基类同名同义故删除，`related_name` 变为默认的 `<model>_set`；
  `Vlan.device` 由可空变必填；`Route` 新增 `device`，与 `vrf.device` 冗余，Saver 入库时用
  `vrf` 保证一致，缺失时挂到设备的 `default` VRF。
- `LtmPoolMember` 原为裸模型，只有 `pool_name` 字符串、没有 `device`，已改为继承 `ConfigBase`
  （migration `0026`）。**保留 `pool_name` 而不是改成指向 `LtmPool` 的外键**：归属靠 `device`
  限定（`LtmPool` 的 `(device, name)` 唯一）。存量迁移只有 `pool_name` 可用，无法唯一映射的行
  （孤儿 / 多台设备同名池）直接删除并在迁移输出里逐条打印。所有按 `pool_name` 查成员的地方
  （`LBPoolSaver`、`analysis/api/analysis.py`、`analysis/path_tracer.py`）**都必须同时限定
  `device`**，否则不同设备上的同名池会互相串。
- `NatRule` 的三个匹配 M2M 是 `blank=True`（不同厂商能给的信息差别很大：cisco 的 `nat` group
  只有 `network_name` / `host_ip` / `public_ip`，给不出任何 service）。
- `static_routes` 的模板字段名不统一（Maipu / Ruijie 用 `subnet_mask`，其余用 `mask`；cisco
  还带 `interface_name` 与 `metric`）：`subnet_mask → mask` 由 `FIELD_ALIASES` 在 Saver 入口
  归一，`RouteSaver` 只读 `mask`。
- `SnmpConfigSaver` 兼容两种产出形态：Huawei / H3C router 的 `community` + `access_type` +
  `host_ip`，以及 H3C switch（Comware V7）的 `target_hosts[].ip` + `securityname`。

**尚未覆盖的两处**：

- `NtpConfig` / `SyslogConfig` 已继承 `ConfigBase` 但**没有 Saver**：模板侧还没有 ntp / syslog
  产出，写了也永不触发。补齐需连模板一起加 group。
- `SecurityZone` 保持裸 `models.Model`：安全域是人工维护的信息，不从设备配置提取。

`parsers/tmpls/running/` 下的模板（`route.ttp`、`arp.ttp`、`mac.ttp`、`lldp.ttp`、
`h3c_route.ttp`）**不在 `ParserFactory` 注册表内**，由路径追踪 / 路由采集接口按名称动态调用；
页面上显示「未关联解析器」不代表可以删。

## 并发（实测结论）

- 解析入库现在只发生在 worker（配置导入任务、采集链、`reparse` 命令）里，Web 请求只建任务。
  **更新已有的 DeviceConfig 不会触发流水线**——`save_model` 只在 `change=False` 时投任务。
- 同一设备的多个任务之间仍然**没有互斥**：例如批量导入与采集链同时命中一台设备，仍可能并发写。
- **不同设备可以并行**：`runserver` 默认多线程，负载是 DB 往返瓶颈（每语句约 0.95 ms），
  socket I/O 期间释放 GIL。实测 4 台设备 4 线程 18.34 s → 5.49 s（3.34x）。
- **同一设备并行会写坏数据**：同一设备 4 线程并发写 4 份不同配置（100 个池），8/8 轮最终成员表
  混进 2–3 份配置的地址，并出现 19 次 `duplicate key ... uni_pool_member_device_pool_node_port`；
  2 线程时间歇性（6 轮 1 次、10 轮 0 次），更难发现。失败被 `_dispatch_savers` 按 Saver 吞掉只打
  日志，HTTP 请求照样返回成功。
- `reparse --workers N` 的并行单位是**设备**，且命令内部保证每台设备只派一个任务（同一 hostname
  重复传入会去重）。它**只保证本命令内部**不同设备并发；批量导入与采集链之间
  没有设备级互斥。

## 批量写实测

200 行规模（合成真实配置）：按 Saver 合计 **53.92 s / 13985 条 SQL → 9.47 s / 2802 条**
（5.7x，每行 6.2 → 1.7 条）；端到端 4 台设备 **37.39 s → 7.64 s**（4.9x），F5 SLB 那台
12.21 s → 0.24 s。剩下每行约 1–2 条 SQL 来自 DRF 自身：`PrimaryKeyRelatedField` 无条件
`queryset.get(pk=...)`（DRF 没有「传模型实例就短路」的分支），以及 `UniqueTogetherValidator`
每次校验一条查询——这两项是「Saver 走序列化器」的固有代价，没有动。

## 管理命令

| 命令 | 用途 |
|------|------|
| `manage.py reparse` | 重跑已入库配置的解析与入库（`force_parse` 语义） |
| `manage.py import_seed links` | 链路采集目标种子文件（json/yaml/csv）全量同步进库（幂等，删库里多余行） |
| `manage.py import_seed inspection` | 巡检目标批量导入（json/yaml/csv；默认增量 upsert，`--prune` 才删多余行） |
| `manage.py import_server_owners` | xlsx 导入服务器负责人 |
| `python scripts/purge_configs.py` | 清理配置解析产物（默认 dry-run，含 analysis 的缓存）——**独立脚本，不是管理命令** |

### `import_server_owners` 的导入约定

- **按列名取，不按位置**：表头顺序可变、允许多余列；缺列直接报错并列出实际表头
  （静默按位置会把 `ip` 串到 `hostname` 上，很难发现）。
- **`ip` 是唯一键**：再次导入同一 IP 就是更新；文件内重复取最后一行。
- **不动 `status`**：这份表没有该列，更新时保持原值，避免把手工停用的记录又导成启用。
- **有非法行整批不导入**（非零退出码）：不做「写一半再报错」，否则操作者不知道落了哪些行。
  整行空白只跳过，不算错误。

### `purge_configs` 为什么存在

配置**原文**只存在一份（Git 仓库），但**解析结果**写进了各资产表，而这些表与
`DeviceConfig` 之间**没有任何外键**——删 `DeviceConfig`、删仓库都不会级联清掉它们，
手工清又容易漏。本脚本把「哪些行来自配置解析」集中到一处，并且默认只报告。

「配置解析产物」用 `ConfigBase.__subclasses__()` 运行时枚举，这个定义自维护：新增 Saver
或模型自动纳入（实测 Saver 里写的模型全是 `ConfigBase` 子类，没有漏网之鱼）。
`AccessFlow` 住在 analysis app，但清理仍归本脚本——它同时动四个域的表
（`InternetAnalysis` 已于 2026-12 随互联网资产分析改资产驱动删除，派生缓存只剩 `AccessFlow`）；
（configs / assets / analysis / core），**所以它不在任何 app 里**：挂在 ingest 时是
`ingest → analysis` 的反向依赖，只能靠「运维工具例外」豁免；挪到 `scripts/` 后脱离依赖矩阵，
豁免自然取消。代价是调用方式从 `manage.py` 变成脚本（容器里同理：
`docker compose -f docker/compose.yml exec app python scripts/purge_configs.py ...`）。

**ARP/MAC 也会被清**（2026-11-16 行为变化）：`ArpMac` 已改为继承 `ConfigBase` 并随家族迁入
configs，因此进入枚举集合。ARP/MAC 是可再生的设备运行数据，被清可接受；契约测试
`tests/configs/test_configbase_registry.py` 锁死 25 个子类集合（含 ArpMac），
`DeviceConfig`（配置快照）刻意不继承基类、不在枚举内。

边界（报告里也会逐条列出）：

- `--with-workflow` 默认关闭：Task/Stage 是工作流历史，但 `Stage.output_data` 可能存着
  配置**全文**（`run_collection_stage` 会写 `{"config": ...}`），要清得显式加；
- `--purge-repo` 删的是**整个**仓库，所以强制要求 `--all`；Git 历史里的原文不做重写；
- 人工 / Excel / 运行态采集的数据不会动。注意 `Route` / `Vrf` 同时也是运行态采集接口
  （`/api/analysis/trace/route-collect*`）的落点，与解析产物共用一张表，按表清无法区分来源；
- 堆叠组：备机不持有配置，产物记在**主设备**名下，所以 `--device <备机>` 会自动折算到
  主设备；
- 数据库删除在一个事务里，文件系统删除不能回滚，放在事务提交之后。

## 外部数据源采集器（`collectors/`）

与「设备配置的采、解、存」并行的另一类采集：从外部系统拉数据给**总览大屏**用。

```
ingest/tasks/dashboard.py: collect_dashboard(source)
  → collectors/dashboard.py: collect(source)（设备组 / Autotask，纯函数式编排）
       ├── zabbix/   查询编排层（client 单例与 DTO 已迁 core/integrations/providers/zabbix/）
       └── autotask/ 工单 / 巡检 HTTP 客户端 + pydantic DTO
  → 返回纯 dict payload（metrics / samples / cases / run，采样时刻 3 分钟对齐）
  → 按 settings.DASHBOARD_WRITE_TASK send_task → ingest.write_dashboard（唯一写库入口，
     业务实现在 ingest/services/dashboard_writer.py）
     成功心跳不建 Task；采集 / 投递 / 写库异常才由 core.tasks.record_failed_task 补失败记录

链路带宽是独立链，不落库：
ingest 链路采集目标表（LinkTarget，单表） → collectors/link_config.py
  → collectors/link_cache.py → queries.link_history（history.get，3 分钟分桶、多监控项取 max）
  → SET dashboard:link:series（TTL > 刷新周期）
  → GET /api/dashboard/?group=linechart 直读
```

三条链的完整梳理（payload 契约、写库幂等、读接口、beat 调度与启动钩子、前端消费、
任务名与测试对账）独立成文：[`dashboard.md`](dashboard.md)。


### 采集日志口径（`netops/observability.py`）

采集 / 同步链的阶段进度统一走 `collect_stage`（with 块）与 `collect_stage_log`（函数装饰器）：
开始 / 完成各一行 INFO，带上下文（account / source / stage 等）、耗时 `elapsed=%.2fs` 与计数
（`ok` / `failed` / `extra`）；逐资源循环用 with 在循环外汇总，不逐条打 INFO。异常原样上抛，
阶段未完成只留开始行——失败日志与失败 Task 仍归任务壳（`_handle_failure` / `record_failed_task`）。
成功链路不建 `core.Task`（心跳口径），日志是唯一运行时进度面，所以阶段名与上下文要可检索。

边界（都是刻意的）：

- **只采集、不写业务库**：`collectors/` 只产纯 dict，写库全部走任务入口
  `ingest.tasks.write_dashboard`（实现 `ingest/services/dashboard_writer.py`，一个事务；
  采集 / 写库分任务、只靠任务名字符串衔接）；链路缓存的读取由读接口直查 Redis。
- **失败隔离**：单组设备 / 单接口 / 单条链路失败只 warning 并跳过，不影响其余数据；
  设备组整批异常仍投一条 `run.status=failed` 让大屏可见，链路全部失败才抛，再向上抛让
  Celery 记 FAILURE。
- **外部 DTO 用 pydantic + `netops.schema.ExtraModel`**（`extra="allow"`，透传原字段，工单的
  `zhixing` / `shijian` / `status` 这类现场字段不会被丢弃）。
- **链路清单只认数据库单表**（`ingest.LinkTarget`；面板与 scope 分组由前端声明）。
  `conf/links.json` 是种子数据，
  `manage.py import_seed links` 导入；`subject` 是稳定数据键，`host` / `ifname` 只在本侧
  使用，不下发免认证接口。

投递与执行分离：beat 只发消息，采集与落库都在 worker；新 interval 条目首轮要等满一个周期
（启动钩子已补投），仓库外的调度器必须先停，否则同一份数据采两遍。

手工触发与排障（不需要等 beat）：

```bash
python manage.py dashboard collect                  # 投递 zabbix + autotask
python manage.py dashboard collect autotask         # 只投一个源
python manage.py dashboard collect zabbix --sync    # 本进程同步采集（采集异常直接打终端）
python manage.py import_seed links [--file x.csv]  # 链路种子同步进数据库（json/yaml/csv，幂等，upsert + 删多余行）
python manage.py dashboard links [--check]       # 链路缓存（--check 只校验数据库链路配置）
python manage.py import_seed inspection [--file targets.csv] [--prune] [--dry-run]  # 巡检目标批量导入（缺省读 INSPECTION_SEED_FILE，默认 conf/inspection.csv，文件缺失跳过）
```

## 大屏供数模型与巡检（2026-12 迁入）

大屏供数三张表（`DashboardMetric` / `ItsmCase` / `CollectionRun`，代理
`RuntimeMonitor` 只给 admin「运行监控」页挂侧栏）与巡检五张表（`InspectionConfig` /
`InspectionTarget` / `InspectionSample` / `InspectionMetricDaily` / `InspectionRun`）
从 `analysis` 迁入 `ingest/models/` 包（`dashboard.py` / `inspection.py` 子模块，原
`analysis_*` 表经迁移重命名为 `operator_*`，历史数据不动）。

巡检链：beat 每分钟 `ingest.inspection_tick`（空跑不建 Task）→ 到点
`ingest.dispatch_inspection` 读启用目标建一条 `inspection_run` 两阶段 `core.Task`
→ `ingest.run_inspection_collect_stage`（统一引擎 `collectors/inspection.py`：解析 ID →
批量取 history → 按天分桶，payload 落 `Stage.output_data`）→
`ingest.run_inspection_write_stage`（唯一写库入口：回写目标缓存 → 明细 / 日统计 upsert →
批次，并把当天统计按目标 `topic` 分组物化成大屏行（每个 topic 一组
`DashboardMetric(inspection/<topic>/list + summary)`，另写一行
`group=dashboard_overview` 的 list + summary汇总这三类 topic，供主站概览卡读；见
[`dashboard.md`](dashboard.md)）；
`ingest.prune_inspection` 每日建滚存 Task、`ingest.run_inspection_prune_stage` 按保留期清理。
接口在 `apps/ingest/api/inspection.py`（`/api/ingest/inspection-*`）；大屏巡检面板由
物化行驱动，两条链的完整口径见 [`dashboard.md`](dashboard.md) 与本节任务名（唯一定义处
`netops/settings/base.py`）。

### 巡检目标批量导入（`inspection_import.py`）

目标一行一条、现场几十上百条，只靠 admin 逐条点不现实，所以给一个文件入口：
`manage.py import_seed inspection --file targets.csv [--prune] [--dry-run]`。文件读取与链路种子
共用 `netops.config.load_config_file`（JSON / YAML / CSV，按扩展名识别，`--format` 可显式指定）。

| 口径 | 约定 |
|------|------|
| 列 | `topic` / `host_param` / `item_param` 必填、`enabled` 可空（默认启用）；出现 `hostid` / `itemids` 直接报错——它们是采集侧解析缓存，由写库任务回写，不该由文件覆盖 |
| 同步语义 | 默认**增量 upsert**：库里多出来的行不动（admin 手工加的目标不会被一份文件抹掉）；`--prune` 才按「文件即权威」删除，删除会级联清掉该目标的历史明细与日统计 |
| 与链路侧的差异 | 链路种子 `import_seed links` 保持**全量同步**（它是初始化入口，「文件即权威」是它的原语义，不改） |
| CSV 细节 | 表头即字段名；`utf-8-sig` 吃 Excel 导出的 BOM；空单元格 = 该列缺省（走字段默认值）；开关列认 `true/1/yes` 与 `false/0/no` |

## Excel 批量导入（`device_import.py`）

外部资料 → 落库的第二个入口（第一个是采集链）。导入器在 `ingest/device_import.py`，
两个接口（上传分发 / 模板下载）在 `ingest/api/imports.py`；URL 是
`/api/ingest/import-devices/`、name 是 `import-devices`。落库目标仍是 assets 的
模型（Device / DeviceGroup / Cabinet / DeviceConfig…），方向 `ingest → assets` ✓。

- **`IMPORT_SHEETS` 是 Sheet 清单 / 顺序 / 列头 / 导入函数的唯一来源**：
  `import_excel` 按它逐个分发，模板下载接口按它生成表头——两边读同一份表，
  加删 Sheet 只改这里。列头必须与各 `_import_*` 里按下标取的列严格对齐
  （改列头 = 改导入函数，反之亦然）。
- **「配置文件」sheet 的 `config_dir` 为空时**取 `DEFAULT_CONFIG_DIR`：容器内是
  data 卷（宿主 `data/` 绑到 `/data`）下的 `configs/`；宿主机直跑时该路径通常不存在，
  表里显式填写即可。
- **用「先查后建」而不是 `update_or_create`**：`DeviceConfig` 代表「某设备在某 commit 上的
  配置快照」，重复导入同一版本不该动它。`update_or_create` 会把已解析好的 `config_json`
  清空，而 `created=False` 又不触发重新解析，解析结果就永久丢了。
- **两类入口都投递 celery 链**：每台设备解析 + 入库要 0.2–12 s，几十行就是几十秒串行；
  后台新增与批量导入都只建任务（解析 → 存储），请求里不跑流水线。
- Sheet 顺序有意义：「设备组」排在「设备」之后（行里的设备必须已存在）；组名 / 角色
  不填表，由导入推导。

**为什么整个模块在 ingest 而不是 assets**：它最后一步是 `core.repo.save_config`（写 Git
仓库）与 `workflow.submit_config_job`（投递采集链），两者都是 ingest 的能力；留在 assets
就是 `assets → ingest` 反向依赖（依赖矩阵禁止）。
