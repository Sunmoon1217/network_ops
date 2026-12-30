# analysis：路径追踪、策略展开、访问流

`apps/analysis/` 是**只读消费侧**：读 ingest 解析入库的资产，算出路径、访问流与缓存，
不反向依赖 assets / ingest。

## 一、路径追踪（`path_tracer.py`）

模拟报文从源到目的逐跳转发：

1. 整理源目地址端口，找源/目的设备（先按 Subnet 的 gateway 找网关设备，再退到接口地址）；
2. 查源目 VRF，相同则直接返回一跳；无端口且源在 `internet` 时要报错（必须给目的端口）；
3. 循环（`MAX_HOPS = 50`，同时做 VRF 环路检测）：LB 检查 VS → 防火墙策略匹配 →
   NAT 转换 → 查最精确路由 → 直连则结束 → 否则切到下一跳设备与接收接口的 VRF。

`original_src` 单独留一份：策略匹配始终用**原始源地址**，NAT 改过 `current_src` 之后
不能拿它去匹配策略。

### VRF 判定优先级（`_find_vrf_for_ip`）

Subnet 表有 `0.0.0.0/0` 兜底，所以必定命中，不需要回退到 Interface 表：

1. `subnet.vrf` 非空 → 直接用它；
2. 子网带「专线」tag → 用合作方名称当 VRF（没有合作方 tag 时叫「未知合作方」）；
3. `prefixlen == 0` → `internet`；
4. `datacenter` + `security_zone` 都有 → 走路由表跟踪（下一节）；
5. 有 gateway → 网关设备的 VRF（优先 `default`，否则取 pk 最小的那条）；
6. 其他 → `default`。

### 路由链跟踪（`_find_vrf_from_routing_table`）

取所有「包含该网段、且前缀长度相同」的路由，按设备分组各留最长前缀，然后从任意设备
沿下一跳（IP 或出接口）走，**终点 = 没有该网段特定路由的设备**（只剩默认路由那台）。
例：

```
intyw-cs:default       /23 → intyw-fw
intyw-fw:default       /23 → intyw-cs:VRF-INTYW
intyw-cs:VRF-INTYW     /23 → intyw-slb
intyw-slb:default      default → intyw-cs:VRF-INTYW   (无 /23 特定路由，是终点)
```

终点是 `intyw-slb:default`，返回 `default`。

### 已知坑（改之前先看）

- **路由版本必须显式比对**：`ipaddress` 的 `subnet_of` 在 IPv4/IPv6 混用时会抛
  `TypeError: not of the same version`。早期靠 `# type: ignore` 掩盖，结果是
  「IPv6 静态路由 + IPv4 目的地址」让整个追踪接口 500。
- **`vrf_name` 必须是字符串**，不能赋 `Vrf` 对象：它后面会被拿去
  `Vrf.objects.filter(name=...)`、放进 `visited_vrfs` 做环路判断、塞进 `HopResult.vrf`
  直接返回；赋对象会查询匹配不上、环路判断永不成立、接口序列化 500。
- **索引进去（`TraceIndex`）**：`trace_path` 入口构建请求级 `TraceIndex`——子网 / 地址簿 /
  追踪路由全量预载并把网段字符串预解析成 `ipaddress` 对象，策略 / NAT / VRF 路由表按
  设备 / VRF 懒加载，整条追踪复用、用完即弃。早期是模块级 `_subnet_cache` / `_route_cache`
  （函数属性），worker 长驻下永不失效会读到陈旧数据，已删除；新增逐跳维度时记得挂到
  索引上而不是直接查库。
- **NAT 端口解析要跳过占位行**：同名服务允许多行端口定义，`any` 占位行的 `port` 是空串，
  `first()` 恰好命中占位就会把存在的端口答成 `None`——所以排除空 port 后按 pk 取首个。
- **LB 后端查询**：`queryset` 与最终实例分开命名，避免类型检查器把后面那个 Optional
  实例当成 QuerySet。

## 二、策略展开与写库（`policy_expand.py`）

一条策略的三个维度是笛卡尔积（7×7×7 ≈ 343 行/策略），但**同一条访问流可能出现在多台
设备、多条策略上**——所以唯一键是归一化后的**十一元组**（源 ip/prefix/range_end + 目的
三段 + protocol/port/port2 + **service_name** + **action**）。目的三段的第一位可为域名
（`dst_ip` 是文本列，域名形态固定 `(归一域名, 0, "")`，通配符 `*.` 前缀）；**源侧不支持
域名**（遇域名成员过滤并告警，全为域名则整条策略不展开，不放大成 any）。命中关系拆成两张表：

- `AccessFlowPolicy`：策略上下文快照，`(device_id, policy_pk)` 唯一，一条策略只存一份
  （hostname / policy_id / name / action / order / enabled）；`signature` 是**已应用策略
  签名**（当前生效配置的版本 hash），空串表示尚未应用/升级前的存量行；
- `AccessFlowHit`：M2M 关系，`(flow_key, policy)` 唯一，`policy` 外键单列索引负责按策略
  删除。**命中即生效，不保留历史版本**（2026-12 去掉了 `policy_hash` 版本列：唯一键从 72
  字节回到 40 字节，删除与写入各省约 1/3 索引维护）。

上下文语义（别改坏）：

- 策略主键而不是内容去重——同一台设备上内容重复的两条策略各有一行快照、互不覆盖，
  这正是「设备内重复策略 / 多开」审计的数据来源；
- **策略签名是重建 diff 的基线，不是命中版本**：`AccessFlowPolicy.signature` 记录该策略
  已应用的内容签名，worker 拿它和 configs 域 `ConfigSignature` 对比得到待重建策略；命中
  行本身没有版本，写入事务提交即可见；
- `AccessFlow` 流表**只增不删**（`INSERT IGNORE` + `key_hash` 唯一），重建不删流；
  `has_hit` 标记维护「是否有命中关系」（组事务内写入后置 True，「旧有新无」的空流回落
  False），列表/计数按 `has_hit=True` 走 `(has_hit, -created_at, -id)` 复合索引，
  不再对百万流逐行相关子查询；已无命中的旧流由周回收清理（见下「空流回收」）；
  `?device=` / `?policy=` 过滤由命中侧子查询驱动。

### 按策略分组差异写库（`apply_policies`）

待写策略按估计流数降序排列（大策略先开工），再按顺序累加展开流键，凑满
`ACCESS_FLOW_SHARD_SIZE` 个流键切一组；**组边界只在策略之间**（一条策略的命中不跨组，
超大策略单独成组），组内按 `key_hash` 排序写入。每组一个事务，查询端要么看到该组策略的
旧命中、要么看到新命中：

1. 批量取/建这批策略的 `AccessFlowPolicy` 行（新建时以 `signature=""` 占位）；
2. 组事务：**MySQL 下先比旧命中集合指纹**（`SELECT COUNT(*), SUM(CRC32(CONCAT(flow_key, ':',
   policy_id))) WHERE policy_id IN (...)`，与 Python 侧对新展开的同口径 CRC32 和对比）——
   一致则**跳过读旧与 diff**（省 12 万行经 pymysql 逐行解析的秒级客户端开销），直接到切签名；
   不一致/非 MySQL 时读本组旧命中 `(id, flow_key, policy)` → 展开得到新命中集合 →
   **内存 diff**：只删「旧有新无」的多余命中（按主键 id 分批 `DELETE`）、只插「新有旧无」的
   命中（`AccessFlow` 对新增命中的流键直接 `INSERT IGNORE`，不先查已存在；命中
   `(flow_key, policy_id)` `INSERT IGNORE`）；签名/上下文有变化的行 `bulk_update` 本组
   `signature = target, context = 当前上下文`（**这一拍切换**）。旧命中与新展开一致
   （强制重建且内容未变）时**删除、插入、查流、签名写全部为零**；新设备旧命中集合为空，
   退化为全量插入；
   - 事务提交后只对变化的流刷 `has_hit`：新增命中的流置 True，「旧有新无」的流按
     `NOT EXISTS` 回落 False（单条 UPDATE，无竞争窗口）；放事务外是为了不在事务内长期
     持有 `AccessFlow` 行 X 锁（与并发组插命中时的外键 S 锁互卡出死锁）；
3. 各组立即提交线程池并发（`ACCESS_FLOW_WRITE_THREADS` 个 worker、在途最多 2 倍；
   调用方已在事务内或线程数 ≤ 1 时顺序写），组间策略互斥；**线程独占连接开场设
   `READ COMMITTED` 与 MySQL 会话级 `foreign_key_checks=0`**（消 next-key 间隙锁、去每插一行
   命中的父行 S 锁与外键检查，大幅减少并发组之间的锁等待与死锁）；
4. `check_current=True` 时每组事务前校验目标签名仍等于 configs 域当前签名
   （`ConfigSignature`），过期的策略**整组跳过不写**，留给下次重建。

失败/重试幂等：某组失败只影响该组，已提交的组签名已切换、下次 diff 自动跳过；未提交
的组签名仍为旧值，重放时重新读旧命中再 diff，差集不变。不保留历史版本、没有版本列，
代价是重建期间该组策略短暂不可见。
`apply_policy` 是单策略兼容入口（内部走分组、线程数 1）；`rebuild_device`（`--sync`）
按当前内容签名一次 `apply_policies`（忽略 `ConfigSignature`），并删除已不存在的策略快照，
返回 `(新建流数, 0)`。`--force` 只影响任务层的 diff（忽略签名未变、全部策略进入重写），
写库层不再有单独的「清空重写」路径；无变化时差异写库只读不写，成本是读旧命中回表 +
展开比较。

`delete_policy_state(device_id, pks)` 删除一组策略的命中与 `AccessFlowPolicy` 快照
（流不删）；重建链路不删流。

### 空流回收（`flow_prune.py`）

流表只增不删，`has_hit=False` 且无任何命中的旧流靠周回收清理：beat 周期条目
`accessflow-prune`（每周日 03:00）与 `manage.py prune access-flows` 共用
`prune_orphan_flows()`。纯 SQL 分批：SELECT 走 `(has_hit, -created_at, -id)` 索引取候选 id
（`has_hit=FALSE AND created_at < NOW() - N 天 AND NOT EXISTS 命中`），再按主键批量
`DELETE`；DELETE 条件重复 `has_hit=FALSE` 与 `NOT EXISTS`，避免与并发重建误删（外键也会拒绝），
冷却期（默认 7 天）避开刚建、`has_hit` 尚未刷新的流。默认每批 5000 行、最多 200 批、
批间 sleep 0.2s；不建 core.Task，失败由 Celery 记 FAILURE。不采用数据库存储过程
（MySQL 专有、双后端不兼容、无日志/Task 可观测）。

### 性能与批量

- `_existing_flow_hashes` 按 5000/批单列 `key_hash IN` 查已存在流，新建流按 2000 行/批
  `INSERT IGNORE`；
- 命中批量写 5000 行/批（`ignore_conflicts=True`）；每组流键默认 5000，组大小按策略边界取整；
- 流表 `updated_at` 不随关系新增/策略变化刷新（无业务消费），模型默认排序为
  `(-created_at, -pk)`；
- 强制重建的耗时主要是命中表的逐行删写（106 万行删约 25–40 秒、写约 60 秒），是 InnoDB
  索引维护的物理成本；反复重建会把表写脏（delete-mark / 页分裂），耗时对比前先
  `OPTIMIZE TABLE analysis_accessflowhit`（InnoDB 上等价于在线重建）再测；
- 旧 `sync_device` / `reset_device` / 16 桶哈希排序 / 版本共存切换等路径已移除。

几个容易忽略的归一规则：

- 地址维度的「任意」哨兵是 `("0.0.0.0", 0, "")`，与显式 `0.0.0.0/0` 同键——语义相同；
- range 没有前缀语义，`prefix` 固定 0，区分度靠 `range_end` 非空；
- 空地址组（PolicySaver 的占位记录、或还没填内容）按 **any** 处理——宁可保守标成
  「任意」也不静默丢掉整条策略；
- `action` 在键里再兜一次底（`allow/deny` 小写）：模型 choices 管不到没走序列化器的手工数据；
- `port` 空即空串（非 NULL，进流键；NULL 与 `""` 会哈希成两个键），纯数字去前导零（`080 == 80`），
  `port2 == port` 时归一成空串（`80-80` 就是单端口）；
- `protocol == "icmp"` 的服务行出口处强制无端口（`("icmp", "", "")`）：ICMP 没有端口语义，
  存量行可能带着模板误抓的 type 值（`icmp type 8` → port=8），不清会让这条流与其它设备
  真正的 icmp 行分裂成两个键；
- **占位服务以服务名作为解析依据**（`service_name` 键位）：内置（预定义）服务、服务组等
  在配置里没有定义段、解析不出协议端口的引用，展开成 `(any, "", "", 名字)` 单独成键，
  **不与真正的 any 流混键**——把「只放行 http」算成「任意服务放行」会放大审计口径；
  同名内置服务跨设备同键聚合。占位标记来自 `Service.placeholder`（见 handbook/ingest.md）。

### 哈希身份（`key_hash` / `flow_key`，2026-12，3a）

- `AccessFlow.key_hash`：规范十一元组的 `blake2b-128`（hex 32 位，JSON 序列化后哈希）唯一列，
  是流的**稳定身份**，也是流表上唯一的约束；自增 `id` 保留（API/展示/排序不变）。11 列只作
  展示、搜索与排序的属性列，不再另建唯一约束（hash 由 11 列确定性生成，两者逻辑重复；
  11 列索引很宽，每条 `INSERT IGNORE` 含被忽略的都要多检查一棵索引树）——
  `analysis.0018` 删除，大表在线 `DROP INDEX` 需等元数据锁，在维护窗口执行。
- `AccessFlowHit.flow_key`：`ForeignKey(AccessFlow, to_field="key_hash", db_column="flow_key")`；
  写命中关系直接用预先算出的 hash，**不回查流 id**，关系直接 `bulk_create(ignore_conflicts=True)`。
- 迁移 `analysis.0017_accessflow_final`（分支压缩后的最终态）：从 `0016` 一步到最终结构——
  `AccessFlow.key_hash`（回填+唯一）、`has_hit`（按现有命中回填）+ `(has_hit, -created_at, -id)`
  索引、`dst_ip` 改 `CharField(255)`、`AccessFlowPolicy.signature`、命中表 `(flow_key, policy)`
  唯一（先去重）与 `(policy, flow_key)` 覆盖索引（`idx_af_hit_policy_flow`，读旧命中不回表），
  并**依赖 `configs.0007_mysql_full_collation`**（全库 collation 必须先在全新库/测试库里转成
  `utf8mb4_0900_as_cs`，否则 varchar 外键与 `CONVERT TO CHARACTER SET` 会撞 `errno 3780`）。
  原分支上的 0018–0023（含 0019 加 `policy_hash` / 0022 删的回退动作）已合并进这一个迁移；
  已按旧 0017–0023 执行过的测试库对账：`migrate analysis 0016 --fake` 再 `migrate analysis --fake`
  （表结构已是最终态，不改表）。
- 规范化规则冻结：`flow_key_hash` 算法一旦上线不能改（改规则等于全量重算 `key_hash`）。
- 迁移 `core.0019_rename_access_flow_shard_setting`（分支压缩）：原 0019（默认值 1000→5000）
  与 0020（改名 `ACCESS_FLOW_WRITE_BATCH` → `ACCESS_FLOW_SHARD_SIZE`）合并为一个数据迁移。
- 改了 `policy_hash` 输入（例如去掉 `policy_pk`）属于算法变更：旧 `ConfigSignature` /
  `AccessFlowPolicy.signature` 里的 hash 会与新算的对不上；部署后需重新触发一次配置保存/
  reparse 刷新 `ConfigSignature`（随后首轮任务会把所有策略判为变化重建），否则两边旧 hash
  相等会继续跳过。

### 配置对象哈希与当前签名（`configs/signature.py`、`ConfigSignature`）

`configs/signature.py` 是配置对象的**内容哈希**（通用入口 `object_hash(kind, payload)`：
blake2b-128 hex 32 位，`kind` 区分对象域，后续 GTM/LTM 等对象域可复用）：

- `address_book_hash`：归一展开后的地址三段集合（域名占 `(域名, 0, "")`；组递归展开、
  嵌套成员变化会传导）；
- `service_hash`：归一后的 `(protocol, port, port2, service_name)`（与展开同源）；
- `policy_hash`：所引用地址簿/服务 hash 集合 + `action` + 上下文（含名称、order、enabled
  等，上下文变化也换 hash）→ 共享依赖变化自动传导到所有引用它的策略。**不包含 `policy_pk`**：
  策略身份由外层 `(device, policy_pk)` / `policy_id` 表达，hash 只表示内容版本（同内容
  重复策略 hash 相同但各有自己的行/签名），这样新策略写库前也能用同一套输入算候选签名。

归一函数（`addr_parts` / `dim_parts` / `service_parts` / `policy_action` / `context_of` /
`device_policies`）统一放在 `configs.signature`，`analysis.policy_expand` 反向 import 复用。

- **当前签名落 configs 域**：`ConfigSignature(device, kind, object_pk, hash)`，Saver 顺序由
  `configs.savers.registry.build_saver_payloads` 固定为
  `ServiceSaver(10) → AddressBookSaver(20) → PolicySaver(30)`；配置保存收尾
  （`ingest.pipeline.finalize_config_save`）统一 `sync_policy_signatures(device)` 整体重算
  并 upsert（删除已不存在策略的行）——地址簿/服务单独变化也能传导到引用策略；
- **已应用签名落 analysis 域**：`AccessFlowPolicy.signature`（只由访问流任务写）；
- analysis 域**不写** configs 域的表：`ConfigSignature` 只读，Saver 独占写。

## 三、访问流链路

```
配置保存收尾（ingest.pipeline.finalize_config_save）
  → sync_policy_signatures(device) 写 configs.ConfigSignature 当前签名
  → configs.trigger.request_rebuild（事务提交后建 core.Task：access_flow_rebuild，目标=设备）
        │
celery worker（analysis.run_access_flow_rebuild_stage，队列 access_flow，多进程并行）
  设备锁内：
    读 ConfigSignature 当前签名 vs AccessFlowPolicy.signature 已应用签名
    → removed：删除策略命中 + 策略快照
    → changed/added：按策略分组、组事务「读旧命中 → 内存 diff → 只删多余/插新增 → 切 signature/context」
        各组立即提交线程池并发；过期签名策略整组跳过
  → 阶段 success（output: flows / hits / policies / removed）或 failed
```

- **不再有 Redis Stream / 独立 consumer / 单写者**：worker 自己直接写库，任务成功即写库
  成功，失败由 Celery `acks_late` + 重试/下次配置变更收敛；
- **同设备互斥**：`analysis.flow_runtime.device_lock`（Redis `access_flow:device:<id>`，
  TTL 120s、后台线程每 30s `extend` 续期、`blocking=False`；锁构造必须 `thread_local=False`，
  否则续期线程读不到 acquire 写的 token）保住同设备同策略串行——长任务
  不会被 TTL 误过期，进程被杀后残留锁最多 120s（小于 150×2s 重试预算）；拿不到锁转
  `DeviceBusyWaitError` + `self.retry`（间隔 `ACCESS_FLOW_RETRY_SECONDS` 默认 2s，150 次上限），
  重试耗尽时把阶段明确置 `failed`（不再留在 running）；`netops.celery` 的过滤器在 Celery
  日志配置/prefork 子进程初始化后重挂，正常等待的 retry 行不刷屏；
- **分组并发**：`ACCESS_FLOW_SHARD_SIZE`（默认 5000 流键/组）按策略边界切组（一条策略的
  命中不跨组，组内按 `key_hash` 排序写）；各组立即提交线程池并发（`ACCESS_FLOW_WRITE_THREADS`
  默认 4，在途最多 2 倍），每线程独立 Django DB 连接、结束 `connection.close()`。组间共享点
  只有 `AccessFlow` 的唯一 `key_hash`（`INSERT IGNORE` 安全）、`has_hit` 行锁与 InnoDB
  唯一索引锁等待/死锁（需事务重试）；大策略组按估计流数排前调度（避免小组排队等大组），
  删除耗与策略旧命中数成正比，总时长由最大组决定；
- **执行期间配置又变**：每组写前校验 `target == ConfigSignature` 当前值，
  不等则该策略整组跳过不写，新任务按最新签名重建；
- **只投递防火墙**：访问流只来自防火墙策略，`configs.trigger.request_rebuild` 对非防火墙
  设备静默跳过（`--force` 也不投递）；`rebuild access-flows --all` 只遍历防火墙设备，
  `--device` 指定非防火墙时输出跳过提示；
- **投递总开关**：`ACCESS_FLOW_DISPATCH=false` 时配置保存不建任务、已排队任务执行也直接
  success + skipped（`--sync` 仍绕过）；手工 `rebuild access-flows --force` 把 `force=True`
  写进任务参数，绕过开关并忽略签名未变跳过（全部策略进入重写，写库路径与增量相同）；
- **预期等待不刷屏**：`DeviceBusyWaitError` / `BackpressureWaitError` 由 `netops/celery.py`
  的 `ExpectedRetryLogFilter` 压掉 retry 日志；真实异常照常打印；
- 逐策略流式展开、按策略边界分组、组内按 `key_hash` 排序写入，单组内存有界。

### 任务名、任务类型与依赖方向

执行任务名（`settings.ACCESS_FLOW_TASK`）与 core 任务类型名
（`settings.ACCESS_FLOW_TASK_TYPE`）分开定义：

- configs 侧（`configs.trigger`）**不 import analysis**，只按类型名调
  `core.tasks.create_task(target_type="device", target_id=..., target_label=...)`，
  任务页因此可查；
- 类型由 `analysis/apps.py` 的 `ready()` 注册（`creatable=False`，不给用户手工建）；
- 装饰器 `name=` / `CELERY_TASK_ROUTES` 的 key 由
  `tests/analysis/test_access_flow_task.py` 与 `ACCESS_FLOW_TASK` 对账；
- **升级注意**：旧 Redis Stream 里的残留消息与新代码无关；升级前停 worker、清空
  `access_flow` 队列与 `access_flow_stream` 再滚动；先跑迁移 `configs.0013`、
  `configs.0014`、`analysis.0017`（压缩后的最终态）。旧 `AccessFlowPolicy.signature`
  空串与 `ConfigSignature` 缺失会让首轮任务把所有策略判为变化（等价全量重写命中，
  流表不删）。

### 队列与 worker 部署

`worker` 以 `-Q celery,access_flow --concurrency=2 --max-tasks-per-child=50` 一并消费
（子进程轮换回收 RSS，`CELERY_MAX_TASKS_PER_CHILD` 可覆盖）。`access_flow_consumer`
进程与 `docker/entrypoint/consumer.sh` 已移除（compose 剩下 app / worker / worker-fast / beat
四个应用进程）；`scripts/deploy-host.sh` 同步去掉 `consumer`。

## 四、互联网资产分析（`api/analysis.py`）与 SLB/GTM 链路（`api/lb_chain.py`）

### 链路解析

从域名资产的 FQDN 出发，解析该域名在**所有设备**上的 WideIP 并逐层追到最终后端：

```
GSLB 设备
  └─ GtmWideip（域名，pools 为池名列表）
      └─ GtmPool（池，members 形如 "server_name:vs_name"）
          └─ GtmVServer（GTM 侧虚拟服务器，含 IP 与端口）
              ├─ 未找到 → 结果标记「未找到」
              └─ 找到 → 用 IP:端口 查 LtmVirtualServer
                  ├─ 未找到 → 返回 vserver 的 IP:端口
                  └─ 找到 → LtmPool → LtmPoolMember
                      └─ 用成员的 IP:端口 再查 LtmVirtualServer（级联 LB，最多 3 层）
```

整个过程只做 4 次查询（WideIP / GTM VServer / LTM VS / LTM 成员各一次），再在内存里
索引匹配，避免逐条查库。

**2026-12 起资产驱动**：域名清单与归并键（`fqdn#rtype#scope`，内外网按 WideIP 来源设备
是否在「外网GTM」分组判定）来自 `assets.DomainAsset`
（`sync_soft_assets` 从 GTM 配置行归并产出），不再按 GSLB 设备触发分析。
解析与扁平住在 `analysis/internet_soft.py`；2026-12 下旬起读侧不再现算——
全量解析落快照表 `analysis.InternetSoftRow`（重建入口见下节），
`GET /api/analysis/internet-analysis-soft/` 与 `/export/` 只查快照。
原先按设备分析的 `InternetAnalysis` 缓存表与 `analyze` 端点、以及 7 列链路页用的
按域名链路 / 7 列导出端点均已删（7 列口径被全字段大表覆盖；旧路由
`/tools/internet-asset` 重定向到新页）。

### 三个容易踩的点

- **GTM 池成员有三种形态**：模板产出 `{"server_name", "vs_name"}`、`GtmPoolSaver`
  入库后的口径 `{"server", "vserver"}`（`_normalize_members` 会改名）、手工录入的
  `"server:vs"` 字符串。只认第一种会让 `vs_name` 恒为空，链路在第一步就被判成
  「GTM 虚拟服务器未找到」。
- **IPv6 地址必须规范化后比较**：`GtmVServer.ip_address` 是 `GenericIPAddressField`
  （Django 已小写 + 压缩），`LtmVirtualServer.vs_address` 是 `CharField`（原样存）。
  直接字符串比较时 `2001:DB8::1` / `2001:0db8::1` 匹配不上，IPv6 链路断在
  「找不到对应的 LLB 虚拟服务器」。
- **地址与端口分隔符是 `#`，不是 `:`**：IPv6 本身带冒号，`2001:db8::1:80` 分不清哪段
  是端口（`[...]:80` 虽标准，但 IPv4 用方括号又多余）。`#` 不可能出现在地址里，
  含义唯一且紧凑。展示层的 `地址#端口` 拼接在后端 `*_target` 字段完成，
  前端直接读属性（原 `internet-asset.vue` 的同名前端常量随 7 列页删除）。

### 软资产全字段大表（internet-asset-soft，2026-12）

**重建（写侧）**：`rebuild_internet_soft`（`analysis/internet_soft.py`）对全部
`DomainAsset` 逐资产解析链路（复用一次 `_AssetIndex` + `_load_owner_records`；
每行资产按自己的 `fqdn + rtype + scope` 过滤 WideIP，内外网与归并链路同口径），
`build_soft_rows` 扁平成「一行 = 一条完整链路」的全字段宽表，delete + bulk_create
单事务落 `analysis.InternetSoftRow`——`payload` 存整行、`seq` 保持展示序、
`fqdn` 与 `asset_key`（资产归并键）冗余列做过滤索引、`generated_at` 记重建时刻。触发：beat 周期条目
`internet-soft-rebuild`（投 `analysis.refresh_internet_soft`，默认每天，
`INTERNET_SOFT_REBUILD_SECONDS` 可调）或手动 `manage.py rebuild internet-soft`；
重建期间读接口仍查旧快照，事务提交后一次性切换，重复执行幂等。

**读侧**：`GET /api/analysis/internet-analysis-soft/` 对快照表分页——过滤参数经
`_filter_domains` 在域名资产层完成（search / device / inconsistent 与列表接口同款），
行按 `asset_key` `__in` 关联（同 FQDN 的内外网 / 不同 rtype 各成一行，快照互不串行）、
按 `seq` 排序；`/export/` 出 xlsx。这是唯一的
链路查询页，原先 7 列链路表的口径已并入。列口径要点：

- **LTM 三级同构列**：`l1_*` / `l2_*` / `l3_*`（LLB / SLB / 三级级联），列组 = 设备名 /
  VS名 / 地址 / 端口 / 掩码 / 协议 / 状态 / 源地址 / SNAT / 会话保持 / Profile / iRule /
  池名 / 池算法 / 池监控 / 成员名 / 成员地址 / 成员端口 + `matched`（是否级联到下一级）。
  深度上限与 `MAX_NESTED_DEPTH` 一致（`SOFT_LEVEL_COUNT`）。
- **终点语义修正**：`final_target` 按路径**最后一级**的池成员取（`final_type`：
  `server` 真实服务器 / `vs` 无成员的 VS 终点 / `gtm_vip` 断链回退），负责人按它反查——
  多层链路下终点不是中间 VS 地址，负责人不错位。
- **地址与端口合并**：`gtm_target` / `l{n}_target` / `l{n}_member_target` / `final_target`
  都是 `地址#端口`（分列字段仍保留）。
- **后端保留、前端不展示**的字段：CI（走域名资产列表接口）、各段设备名
  （`device_hostname`）、`is_active`、`mask`、`snat_type` / `snat_pool`。
- **负责人三列**：`owner` / `owner_hostname` / `owner_status`——重建时 `_load_owner_records`
  含停用记录（`owner_status=disabled`），一并固化进快照；未登记三列全空。
- 前端页面 `frontend/src/netops/views/tools/internet-asset-soft.vue`
  （`/tools/internet-asset-soft`，菜单「域名资产关联关系查询」——唯一的链路查询页，
  7 列链路页已删，旧路径 `/tools/internet-asset` 重定向至此；资产浏览本身在
  `/asset/domain` 域名资产页，与本页「资产 → 链路」的定位互补）。
- **导出**：`GET /api/analysis/internet-analysis-soft/export/` 按同款过滤参数出
  xlsx，列序与页面展示列一致——表头 / 行值 / 列宽同出 `_build_soft_export_columns`
  一份 spec，加列不会漏设宽度；CI / 设备名 / is_active / mask / SNAT 不进导出
  （与展示口径一致，接口响应里仍保留）。
- **页面过滤器**：页面挂 search（域名 / CI 标识）、内外网切换（全部 / 内网 / 外网，
  `scope` 参数在域名资产层过滤，与 `/asset/domain` 列表页同款控件）与「仅看配置不一致」——
  域名资产是软资产（归并键 `fqdn#rtype#scope`），资产查询与设备无关，链路按资产维度
  跨设备解析全部部署；部署设备只是资产上的展示属性，不作为过滤维度。
  接口的 ``device`` 参数保留（``_filter_domains`` 未动），页面不再暴露。
- GTM 段列：WideIP（域名 / rtype / 算法 / 部署设备 / is_active）+ 池（条目 order/ratio、
  名 / 算法 / 备选 / 回退 / 回退IP / TTL / 监控 / is_active）+ 成员（order / ratio /
  状态 / 监控）+ GTM 服务器（名 / 数据中心 / 监控 / 产品类型）+ GTM VS（名 / 地址端口 /
  监控 / 启用位）。

### 互联网资产统计（internet-boundary，2026-12 重构）

与软资产大表（域名驱动、自上而下）**反向**：以**设备分组**命中的边界负载均衡为基准，
自下而上从 VIP 出发查域名与成员。旧「边界 VS → 池成员一跳」口径与配置解析域依赖
已**整体废弃**，计算逻辑收敛到 `apps/analysis/services/internet_boundary.py`
（API 层只做参数解析 / Redis 缓存 / 分页 / 统计按钮）。

- **设备分组（运行级配置）**：`NETOPS_BOUNDARY_GROUP_KEYWORDS` 是**分组名 → 关键字数组**
  的 JSON（默认 `{"生产": ["INT-BR", "INT-LLB"], "测试": ["TEST-LLB"]}`），
  `Device.hostname` **整段子串命中**（大小写不敏感）+ `device_type` 限负载（`slb` /
  `gslb`）——LB 资产的 `environment` 字段不可靠，**分组只认设备名关键字**。
  env 覆盖用 JSON 串写法；设置页存非法值回落默认（`_group_keywords`）。
- **基线 VIP**：分组设备挂的 `LoadBalancerService` 资产（资产 `devices` 回挂主机名命
  中分组），排除全零 `0.0.0.0` / `::`；行 key 就是 `f"{address}#{port}"`，实测与
  `asset_key` 100% 一致，成员解析直接拿它当资产 key 查全表。
- **域名反查**：`DomainAsset.vips` 建两张表——精确 `地址#端口` 与裸地址桶（`地址#0`
  / 无端口条目只进后者）；VIP 先精确命中，**未命中按裸地址回退**（GTM VS 两成端口是
  `0`、且记录端口常与 VIP 实际端口不一致，如 GTM 记 443 业务走 8002；回退会把同地址
  所有端口的域名并进来，多端口 VIP 行重复携带同批域名，人工去重口径下可接受）。
  取 `fqdn` 字段（**不是** `ci__name`，后者带 `#A#internal` 后缀）。查不到域名也保留
  行（域名列表为空，前端空值行有提示）。
- **两级级联（全部在资产域，不查配置域）**：公网 VIP 的成员（`member_refs`）查
  `LoadBalancerService` 表全量——命中记**内网LTM VIP**，未命中按地址公私再分流：
  地址非私网（stdlib `ipaddress.ip_address().is_private`，IPv4/IPv6 同口径，全零
  地址也排除）记**外部地址端口**，否则记**服务器地址端口**；内网LTM VIP 的成员
  **不再展开**，一律按公私分流进服务器 / 外部两列。
  边界设备上的内层 VIP 自己也各算一条基线行。地址解析失败（空串 / 裸主机名）保守
  留服务器列；外部列与服务器列**互斥**（每个未命中成员只进其一）。
- **行粒度**：公网 VIP × 域名 × 内网LTM VIP（多值取笛卡尔），域名 /
  服务器 / 外部地址端口都是列表（行内去重排序）。7 列：环境 / 域名 / 域名VS端口 /
  公网地址端口 / 内网LTM VIP / 服务器地址端口 / 外部地址端口。
- **域名VS端口**（`vip_vs_ports`）：该域名在 `DomainAsset.vips` 里对应 VIP **记录的端口**
  ——**域名归属**精确命中只认本 `地址#端口`、未命中按裸地址回退（不掺同地址别的
  域名的域名）；**展示端口**取并集：本行端口的记录 ∪ 同地址本域名其他端口的记录
  ——行本身按 `地址#端口` 拆分，同域名的多端口 VS 登记在任意行都能看全，
  避免精确命中行只剩单端口看不出同地址还挂了别的 VS。`#0`（透明发布 VS）
  原样保留展示 `0`；`vips` 无端口写法没有端口信息，落空。
- **Redis 整表缓存**（`internet_boundary:rows`，JSON，TTL 1 小时）：GET 无缓存自动
  现算；「统计」按钮（POST）强制重算并覆盖缓存；并发重算靠 redis 锁
  （`SET NX EX`，30 分钟），拿不到锁返回缓存里的旧数据。响应带 `computed_at`。
  现算只查 4 类资产 + 设备 + 域名全量各一次，实测秒级。
- **过滤器**：`group`（多选，**注意 axios 默认把数组序列化成 `group[]`**，后端两种
  key 都认）+ `search`（全局搜索，命中行序列化的任意部分）+ 标准分页
  （`StandardPagination`，page_size 上限 500）。
- **接口**：`GET/POST /api/analysis/internet-boundary/` + `/export/` 出 xlsx（8 列与
  页面一致）；前端 `/tools/internet-boundary`（路由保留旧路径），菜单与标题
  「互联网资产统计」。

## 设备组配置合并（`api/groups/common.py` + `groups/ltm` / `groups/gslb` / `groups/firewall`）

三处共用一套组口径与合并信封，差异只在「同一条配置怎么认」与「冲突怎么取值」：

- **组口径**：`cluster` 只给 GSLB；`ha` / `failover` 给 LTM 与防火墙；单机 / 堆叠不参与
  （堆叠备机无配置，归属主设备）。未入组设备各自成单机组——GSLB 的需求口径是「单机也算
  集群」，集群键 `device-<id>`；一台设备在多个组时按组名 + id 排序取第一个。
- **信封**：每个合并条目带 `device`（出现它的设备主机名按序逗号拼接）、`inconsistent`
  （同名条目取值不同）、`conflict_fields`（不一致的字段名）。
- **合并策略**：条目集合按自然键并集——GSLB（域名 + 记录类型）→ 池 → 成员；LTM（VS 名）
  → 池 → 成员（名称 + 端口）；防火墙策略按 `policy_id`、NAT 按 `order`（策略有序，并集
  会破坏顺序语义，所以只去重）。标量冲突统一取「主机名排序第一台 + 标注」；列表型
  （profiles / iRules / monitor）取并集，不算冲突。
- **读时算、不落库**：每组若干次查询 + dict 组装，配置重解析随时覆盖，派生表只会背上
  失效同步的包袱；资产分析落库的是它自己的结果缓存，不是这份中间态。
- **URL**：GSLB 集群有独立前缀 `/api/analysis/gslb-clusters/`（带 cluster 维度的返回结构，
  刻意不混进 `lb-chain` 的旧接口）。

## 五、队列积压巡检（`monitor/queue.py`）

访问流已改为 worker 直写（见第三节），链路积压看 Celery 队列排队数（`LLEN`）与执行中未确认
数（`unacked` hash）；旧访问流 Stream / 消费者心跳字段仅为兼容 API 形状保留（Stream 已无
生产者，空则全零），不再触发心跳/Stream 告警。采集供四个出口共用：

- `manage.py queue`：人看表格 / `--json` 机器可读，超阈值退出码 1（可接 cron 告警）；
- `/api/analysis/queue-status/`：前端 Home 页的积压监控卡片、「任务监控 → 运行监控」页签的
  队列积压组，每 30s 轮询；
- `manage.py queue backlog`：积压**明细**（`collect_backlog`），回答「积压了哪些」（Celery
  队列头部消息；Stream 两段为空）；
- `/api/analysis/queue-backlog/`：积压明细的 HTTP 出口（同上 `collect_backlog`）；
- admin「运行监控」页（`/admin/analysis/runtimemonitor/`）：queue / redis / celery 三个采集
  模块一轮快照的服务端渲染，meta refresh 30s 自动刷新，只读、无自有数据表。

采集全是 O(1) 的 Redis 命令（LLEN / HLEN / XLEN / XINFO GROUPS / XPENDING 明细限量 50 条 /
GET），不碰 worker、不碰数据库，30s 轮询无压力。

| 指标 | 口径 |
|------|------|
| `queues` | 各 celery 队列的 LLEN——排队**未执行**的任务数 |
| `unacked` | `unacked` hash 的 HLEN——已取走未确认的**执行中**任务数（worker 死掉会滞留，是先行指标） |
| `stream.lag` | 兼容字段（旧 Stream 无生产者，正常为 0） |
| `stream.pending` | 兼容字段（正常为 0） |
| `stream.top_pending` | 兼容字段（正常为空） |
| `heartbeat_age` | 兼容字段（旧 consumer 已移除，正常为 null；不再告警） |

阈值默认值见 `DEFAULT_THRESHOLDS`（单队列 1000 / unacked 100 / lag 200 / PEL 50 /
重投 10）。**Redis 不可达不抛异常**：返回 `redis_ok=False` + critical 告警——
监控自身炸掉比被监控对象炸掉更没意义。

`collect_backlog` 的三段：各队列 `LRANGE` 头部若干条（broker 消息是 JSON + base64 body，
解不动按原文截断）、Stream PEL 逐条点名、未投递部分（后两段兼容保留）。

### 运行监控页（前端 `/monitor/tasks?tab=status`）

前端「任务监控」页把任务列表 / 运行监控 / 定时任务收成三个页签，共用 `?tab=`
（`tasks` / `status` / `schedule`），旧路径 `/monitor/status`、`/monitor/schedule` 重定向
到这里。运行监控页签按组 30s 轮询四个接口：

| 组 | 数据来源 | 看什么 |
|----|---------|--------|
| Redis | `/api/analysis/redis-status/` | 服务自身健康：内存 / 命中率 / 连接 / 逐出与过期 |
| Celery | `/api/analysis/celery-status/` | 每个 worker 一行（并发 / 执行中 / 待执行 / 累计处理），展开看它声明消费的队列（含实时排队深度与头部消息抽屉）和任务明细 |
| 队列积压 | `queue-status` + `queue-backlog` | 各队列卡、执行中未确认；队列头部消息抽屉 |

Celery 组走 `inspect` 广播：`ping` 必须等满超时才能收齐应答（`monitor/celery.py` 的
`INSPECT_TIMEOUT`，2s），后续 `stats/active/reserved/scheduled` 都带 `limit=worker 数`
提前返回。超时设太小（曾为 0.5s）会让慢半拍的 worker 整个不出现，看起来像「只剩一个
worker」。

「最近完成的 Celery 任务」（收在抽屉里）来自**信号埋点**（`monitor/task_clock.py`），是
worker 实际执行史，与「任务列表」里的业务 `Task` 是两个体系：前者答「worker 跑过什么」，
后者答「业务发起了什么」。两者不要互相印证。

## 大屏供数与巡检（已迁 ingest）

大屏供数域（四张供数表 / 写库任务 / 免认证读接口）与巡检域（统一目标 / 调度 / 写库 /
滚存 / 接口）2026-12 整体迁入 `ingest`，梳理见 [`dashboard.md`](dashboard.md) 与
[`ingest.md`](ingest.md)「巡检」。`/api/analysis/*` 下不再有大屏与巡检路由；本域读供数表
走合法的 `analysis → ingest` import。
