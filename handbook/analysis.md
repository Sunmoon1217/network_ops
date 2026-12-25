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

## 二、策略展开（`policy_expand.py`）

一条策略的三个维度是笛卡尔积（7×7×7 ≈ 343 行/策略），但**同一条访问流可能出现在多台
设备、多条策略上**——所以唯一键是归一化后的**十一元组**（源 ip/prefix/range_end + 目的
三段 + protocol/port/port2 + **service_name** + **action**）。命中关系拆成两张表：

- `AccessFlowPolicy`：策略上下文快照，`(device_id, policy_pk)` 唯一，一条策略只存一份
  （hostname / policy_id / name / action / order / enabled）；
- `AccessFlowHit`：M2M 关系，`(flow, policy)` 唯一，只有两个外键。

上下文语义（别改坏）：

- 策略主键而不是内容去重——同一台设备上内容重复的两条策略各有一行快照、互不覆盖，
  这正是「设备内重复策略 / 多开」审计的数据来源；
- 重跑/重放时快照内容变化才更新、关系缺失才补，幂等且重放零写入；
- 清理按设备索引删除：`policy__device_id = ?` 找关系，再删该设备不再需要的策略快照。

写库方式是**先查后合并 + bulk_create/bulk_update**（不是 `update_or_create`——逐行往返
在万级策略下不可用）。这条路径**只给单写者用**（见下一节），所以不需要 ON CONFLICT / 行锁。
3a 之后流与命中关系改为 `key_hash` 身份 + `ignore_conflicts` 批量写入（见下节），只有策略快照
仍是先查后合并。

流键回查（3a 之前）用**行值 IN**（`(11 列) IN ((...),...)`）而不是逐键 11 列 OR：两者都走
`uni_accessflow_action_key`，但 OR 版单条 SQL 约 229KB 且带 filesort，行值 IN 约 17KB、
走 covering index——10 万键回查 30s → 2.5s（MySQL 8.0 实测，`scripts/bench_accessflow_io.py`
可复跑）。策略快照只按本批 `(device_id, policy_pk)` 回查，不再整设备全量查两次。

首片重置的清理路径有分段计时（`[访问流计时] 重置清理`：收集 / 删关系 / 删策略，末片另有
`清空流`），空流清理改用 `hits__isnull`（LEFT JOIN 判空）+ 2000 id 一批，不再用 `Count`
聚合与 survivors 二次查询；每片写库另有 `写库细分`（流 / 策略 / 关系 + 关系行数）计时。
`_existing_flow_hashes` 用 2000/批 单列 `key_hash IN`；`_upsert_hits` 整片按 `flow_key`
排序（每 5000 流一组）后以 2000 行/批写入，减少往返并缓解随机 hash 在
`(flow_key, policy)` 唯一索引上造成的页分裂（关系行数约 1.3 条/流，写入量本身是硬成本）。
流表的 `updated_at` 不再随关系新增/策略变化刷新（无业务消费，原每片 100~350ms 的纯写放大）；
模型默认排序改为 `(-created_at, -pk)`，字段与接口形状保留为行保存时间。

多片批次的首片**不再立即清空流**：旧流候选 key_hash 暂存 Redis（`access_flow:orphans:<device>:<batch>`，
16 字节/个紧凑二进制，447K 个约 7.2MB），末片写入后再 `prune_empty_flows` 清理本轮未再命中的旧流
并删 key——本轮仍命中的旧流直接复用，避免「删了又建」与 pk 抖动。首片重投时见到候选标记
说明首次已重置，直接按增量重放、不覆盖候选；无 client 的 `--sync` 由 `rebuild_device` 在末片后清理。
判死/过期批次的候选 key 随 TTL（7 天）过期，残留空流由下一轮重建或手工 `rebuild --sync` 收敛。

几个容易忽略的归一规则：

- 地址维度的「任意」哨兵是 `("0.0.0.0", 0, "")`，与显式 `0.0.0.0/0` 同键——语义相同；
- range 没有前缀语义，`prefix` 固定 0，区分度靠 `range_end` 非空；
- 空地址组（PolicySaver 的占位记录、或还没填内容）按 **any** 处理——宁可保守标成
  「任意」也不静默丢掉整条策略；
- `action` 在键里再兜一次底（`allow/deny` 小写）：模型 choices 管不到没走序列化器的手工数据；
- `port` 空即空串（非 NULL，参与唯一约束），纯数字去前导零（`080 == 80`），
  `port2 == port` 时归一成空串（`80-80` 就是单端口）；
- `protocol == "icmp"` 的服务行出口处强制无端口（`("icmp", "", "")`）：ICMP 没有端口语义，
  存量行可能带着模板误抓的 type 值（`icmp type 8` → port=8），不清会让这条流与其它设备
  真正的 icmp 行分裂成两个键；
- **占位服务以服务名作为解析依据**（`service_name` 键位）：内置（预定义）服务、服务组等
  在配置里没有定义段、解析不出协议端口的引用，展开成 `(any, "", "", 名字)` 单独成键，
  **不与真正的 any 流混键**——把「只放行 http」算成「任意服务放行」会放大审计口径；
  同名内置服务跨设备同键聚合。占位标记来自 `Service.placeholder`（见 handbook/ingest.md）。

### 同步语义（`sync_device` / `reset_device`）

`sync_device` = 先合并写入、再删掉该设备不再命中的关系与空快照，整段一个事务（单片消息与 `--sync` 走它）：

- 重放同一批数据时两步都是空操作（**真幂等**，行 pk 不抖动、`created` 不虚高）；
- 策略改了则是新流/新关系并入，旧关系、无用策略快照与空流行被清掉；
- 中途失败不会留下「合了一半」的残局；
- 关系按 `(flow, policy)` 差量维护：policy 指 `AccessFlowPolicy` 行，设备归属由
  `policy.device_id` 决定（旧 JSON 版本靠 `device_ids` 数组成员与 keep 集合做 diff，已删除）。

`reset_device` 用于**多片批次的首片**：同一事务里删掉该设备旧关系与策略快照并写入本片（旧流
不立即删，候选 id 存 Redis 交由末片清理，见上）；后续片只调 `upsert_flows` 增量合并，末片
（`last=1`）写入后再清理候选里仍无命中的旧流。`--sync` / `rebuild_device` 复用同一条分片路径
（单片仍走 `sync_device` 差量，超阈值后首片 reset + 后续 upsert + 末片清空流），管理命令不再整机物化。
多片共用 `batch_id` 与 `seq/last`，消费侧首片写成功后才盖 `access_flow:cleared:<device>:<batch>`，
后片缺标记抛 `ChunkWaitingError`（不 ack 等重投）；`access_flow:batch:<device>` 记最新批次版本，
过期批次分片直接跳过。**滚动升级注意**：旧 consumer 的首片会立即清空流（不写候选 key）；
旧 consumer 也不认识 `mode=delta`（会把增量片当整机片，整机清空后只写变化策略的流，未变策略的命中
会被误删且基线不提升）。混部必须按「停 worker 与 consumer → 清空 `access_flow` 队列与
`access_flow_stream` → 一起上线」执行；若已发生混部误删，删掉 `access_flow:signature:<device>`
让下一轮回退整机全量。

### 哈希身份（`key_hash` / `flow_key`，2026-12，3a）

- `AccessFlow.key_hash`：规范十一元组的 `blake2b-128`（hex 32 位，JSON 序列化后哈希）唯一列，
  是流的**稳定身份**；自增 `id` 与 11 列唯一约束保留（API/展示/兜底不变）。
- `AccessFlowHit.flow_key`：`ForeignKey(AccessFlow, to_field="key_hash", db_column="flow_key")`，
  唯一约束改为 `(flow_key, policy)`。写命中关系直接用预先算出的 hash，**不再回查流 id**；关系
  直接 `bulk_create(ignore_conflicts=True)`，不再先查已有关系（同一 `(flow, policy)` 跨片不重复，
  重放由唯一约束忽略）→ `updated` 返回恒为 0（不再精确统计「变更流数」）。
- 首片候选流改存 `key_hash`（16 字节二进制打包，447K 约 7.2MB）；`prune_empty_flows` 按
  `key_hash IN` + `hits__isnull` 清理，不再用自增 id。
- 迁移 `analysis.0018`：回填 `key_hash` 与 `hit.flow_key`（历史数据用 UPDATE JOIN / 子查询），
  并**依赖 `configs.0007_mysql_full_collation`**——全库 collation 必须先在全新库/测试库里转成
  `utf8mb4_0900_as_cs`，否则 varchar 外键与 `CONVERT TO CHARACTER SET` 会撞 `errno 3780`。
  线上大表（千万级 hits）的回填与加约束需维护窗口。
- 规范化规则冻结：`flow_key_hash` 算法一旦上线不能改（改规则等于全量重算 `key_hash`）。

### 配置对象哈希与按策略增量重建（2026-12）

`configs/signature.py` 是配置对象的**内容哈希**（通用入口 `object_hash(kind, payload)`：blake2b-128
hex 32 位，`kind` 区分对象域，后续 GTM/LTM 等对象域直接复用）：

- `address_book_hash`：归一展开后的地址三段集合（组递归展开、嵌套成员变化会传导）；
- `service_hash`：归一后的 `(protocol, port, port2, service_name)`（占位服务按名、ICMP 清端口、
  端口范围归一等规则与展开同源）；
- `policy_hash`：**引用**所引用的地址簿/服务对象 hash 集合 + `action` + 上下文（含名称、order、
  enabled 等，上下文变了流快照也要变）→ 共享依赖变化自动传导到所有引用它的策略。

归一函数（`addr_parts` / `dim_parts` / `service_parts` / `policy_action` / `context_of` /
`device_policies`）统一放在 `configs.signature`，`analysis.policy_expand` 反向 import 复用，
保证 Saver 与展开用同一套规则、不漂移。

Saver 顺序由 `configs.savers.registry.build_saver_payloads` 固定：
`ServiceSaver(10) → AddressBookSaver(20) → PolicySaver(30)`，其余 Saver(100)——Policy 必须最后写，
它落库后立即 `device_policy_hashes(device)` 算出 `{policy_pk: hash}`，作为任务参数
`task.params["policy_hashes"]` 随 `request_rebuild(..., params=...)` 下发给 worker（任务缺该参数时
回退按当前模型现算）。

**增量判定**（worker `_deliver_incremental`）：

- 基线存 Redis `access_flow:signature:<device>`（JSON `{policy_pk: hash}`，无 TTL），只在批次
  **末片成功后**由首片暂存的 `access_flow:signature_pending:<device>:<batch>` 提升而来；
- 无基线（首次/升级后）→ 整机全量发布（`mode=full`）；
- 与基线 diff：全空 → 直接置 stage success（output `{"skipped": "策略未变化"}`）、不投消息；
  否则 `mode=delta`，首片携带 `delta={"changed": [pk...], "removed": [pk...]}` 与最新签名，
  只展开并发布变化/新增策略的流。
- 消费侧 delta 首片 `reset_policies`：同事务删掉变化+删除策略的旧命中关系、删掉删除策略的
  `AccessFlowPolicy` 快照、写入变化策略的新流（未变化策略的命中关系不动）；旧候选流末片
  `prune_empty_flows` 清理，签名基线同末片提升。重投/多片语义与整机路径一致。

### `AccessFlowPolicy` 与单写者（2026-12 结论，暂不改）

`AccessFlowPolicy` 是 `Policy` 在展开时点的上下文快照，内容与流展开、流键无关，
理论上可由 worker 在展开阶段直写；目前仍归 consumer 单写者，是因为它同时是
`AccessFlowHit.policy` 的外键目标：删快照会级联删 hits、代理 id 被 hits 引用、
首片重置/差量清理要在同事务里删快照、新旧批次在途时还会互相覆盖。
单挪写入只省 ~5s（`_ensure_policies` 4ms/片 + 首片删策略 3.4s + 少量载荷）；
若要做，应与哈希主键 / hit 存稳定身份的改造一起：稳定身份让 worker 只 upsert context，
删除归 consumer 清理路径或独立清理任务（避开在途批次引用）。

## 三、访问流链路

```
configs.trigger（配置保存，事务提交后建 core.Task：access_flow_rebuild，params 带 policy_hashes）
     │
celery worker（analysis.run_access_flow_rebuild_stage，队列 access_flow，多进程并行）
    与签名基线 diff → 未变跳过 / 变化策略 mode=delta / 无基线整机全量
    按片 XADD（batch_id/seq/last，首片带 mode/delta/signatures；policies 单独去重，flows 只带 policy_pk）
                                      │
access_flow_consumer（独立进程，**唯一**写 AccessFlow 的人）
    XREADGROUP → full：单片/旧格式 sync_device，多片首片 reset_device + 后片 upsert_flows
    → delta：首片 reset_policies + 后片 upsert_flows；末片清候选并提升签名基线
    → 入库成功才 XACK
```

### 为什么单写者

并行**展开**没问题，冲突都在**写库**：同一条访问流可能被多台设备的策略命中，多个进程
同时「先查后合并」会互相覆盖关系/策略快照。只有一个进程写，就能沿用先查后合并 + bulk，
而不需要 ON CONFLICT / 行锁；代价是入库吞吐上限取决于这一个进程（单条毫秒级，够用）。

**消费者只能跑一个实例**：消费者组会把消息摊给多个成员，多起一个就变成多写者，
「先查后合并」的前提就没了。compose 里的 `access-flow-consumer` 就是这一个。

### 恢复语义

`XACK` 在事务提交**之后**：消费者崩溃时消息留在 PEL，重启后由 `XAUTOCLAIM` 接管重投
（空闲 60s 才接管，避免抢正在处理的批次），而 `handle_message` 幂等（按 `(flow, policy)`
差量合并），重放不脏数据。处理失败**不 ack**：留在 PEL 等下一轮收尸，失败在日志里持续可见。
多片批次里先到且缺首片标记的后片抛 `ChunkWaitingError`，同样不 ack，等前片/重投补齐。

**重投到阈值判死**（运行级配置 `ACCESS_FLOW_MAX_DELIVERIES`，默认 20，后台「系统配置」可改）：处理**之前**查 XPENDING，
投递次数达标就 `XACK + XDEL` 并打 `critical` 点名设备。原因是超大载荷 OOM 是 SIGKILL，
进程进不了 `except`，只有处理前检查能断掉「重投 → 打挂 → 重启 → 再重投」死循环
（2026-10 事故与 2026-11 复发都是这个形态）。判死丢的只是派生缓存快照，需要时
`manage.py rebuild access-flows --device <H>` 重建；阈值刻意**大于**监控告警线
`max_deliveries=10`，先报警留人工处置窗口。生产侧 `publish` 对单片 ≥5MB 载荷打 warning，
直接点名设备并提示检查分片配置。

### 生产者侧（`tasks.py`）

- 是 `core.Task` 的**单阶段任务**（类型 `access_flow_rebuild`）：每次配置保存建一条，
  任务页能看到排队 / 运行 / 失败与原因；Task 成功只代表**已投递到 Stream**，入库仍由
  consumer 完成，重试耗尽才把 Task 收尾为失败；
- 只做展开与投递，**不写库**；路由到独立队列 `access_flow`；
- **流式展开 + 分片**：`iter_device_flows` 逐策略产出，不整机合并进内存；`publish` 按
  `ACCESS_FLOW_CHUNK_ROWS` / `ACCESS_FLOW_CHUNK_BYTES` 切片，每条消息的 `policies` 只带
  本片用到的策略上下文（按策略去重），`flows` 是 `[[流键, [policy_pk...]], ...]`；
  设备足够小只有一片时（`seq=0,last=1`）仍走整机 `sync_device` 差量；
- 发布前登记最新批次 `access_flow:batch:<device_id>`；同设备持 `device_lock` 串行发布；
- 任务级 `acks_late` + `reject_on_worker_lost`：worker 崩溃/被杀时任务重回队列；
- **背压**：`backlog() > config.get_int("ACCESS_FLOW_MAX_QUEUE")`（运行级配置，默认 500）就
  `self.retry(countdown=ACCESS_FLOW_RETRY_SECONDS)` 让路——
  **绝不在任务里 sleep**，那会占死 worker 进程，执行队列的进程全被占住就整池瘫痪；
- **同设备互斥**：`device_lock` 用 `blocking=False`，拿不到立刻重试（等待同样是占死进程）；
- **投递总开关**：`ACCESS_FLOW_DISPATCH=false` 时触发侧不建任务，执行侧也直接 success +
  `skipped` 不投递 Stream（`manage.py rebuild access-flows --sync` 仍绕过）；
- **重试间隔**：`ACCESS_FLOW_RETRY_SECONDS`（运行级配置，默认 2 秒）控制背压 / 设备锁 /
  瞬时异常后的 `self.retry` 间隔；`max_retries=150` 按此间隔累加；
- **预期等待不刷屏**：Celery 的 `LOG_RETRY` 默认每次重试按 INFO 打一行；背压 / 设备锁重试
  带 `BackpressureWaitError` / `DeviceBusyWaitError` 标记，`netops/celery.py` 的日志过滤器把它们压掉，
  只在任务首次进入等待时留一行 `logger.info`，真实异常重试仍照常打印；
- `max_retries=150` × 重试间隔（默认 2s ≈ 5 分钟）上限：队列持续堵塞时必须以可见的 FAILURE 收场，
  不能无限重试把问题埋掉。

### 关键参数与坑

| 项 | 值 | 理由 |
|----|-----|------|
| `socket_timeout` | 10s | **必须 > 消费端 `XREADGROUP` 的 `block`（5s）**：两者相等时 stream 一空，服务端阻塞满 5s 才回包、客户端 5s 就断读，每轮必抛 TimeoutError（实测消费循环空转 32 次/6 分钟） |
| `decode_responses` | `False` | 消息体按 bytes 处理；**凡读响应做比较/拼接/展示都要过 `as_str()`**——组名是 bytes 时与 str 常量比较恒为 False，`str(bytes)` 又会拼出 `"b'...'"` 伪 ID（喂给 XRANGE 报错） |
| Stream `maxlen` | `ACCESS_FLOW_MAX_QUEUE * 4` | 背压是主动限流，maxlen 是爆内存的最后防线（值为运行级配置，消费/生产侧每次现读，短 TTL 缓存） |
| 心跳 TTL | 300s | 每轮循环**开头**盖章（不能等 `XREADGROUP` 成功：读超时走 except 也该盖章，否则持续失败会让心跳停更、把活着的进程判死） |
| 设备锁 | 600s | 超时后 Redis 自动释放，`release()` 失败只告警 |
| consumer `--count` | 10 | 单轮内存上界：分片后一条消息 = 一片（默认 ≤5000 条），远低于整机快照；处理循环弹出即释放 |
| `ACCESS_FLOW_CHUNK_ROWS` | 5000 | 单片流条目数上限（运行级配置）；超长设备拆成多条小消息，避免 200MB 单条消息 |
| `ACCESS_FLOW_CHUNK_BYTES` | 4MB | 单片载荷近似字节软上限（运行级配置），与行数共同控片 |
| `ACCESS_FLOW_MAX_DELIVERIES` | 20 | 毒消息判死阈值（运行级配置），必须大于监控告警线 10 |
| worker `--max-tasks-per-child` | 50 | 子进程按任务数轮换；大设备展开留下的 RSS 不会归还，长期不轮换会持续上涨 |

**积压口径是 `XINFO GROUPS` 的 `lag`，不是 XLEN**：XACK 不删条目，已消费的会一直躺到
maxlen trim 才走——用 XLEN 会把「消化完了但条目还躺着」误判成积压，阈值调低后必然误触发。
Redis 不可达时 `backlog()` 返回 0（不背压）：真正的失败会在随后的加锁/投递处暴露并转成重试。

**兼容旧 wire 格式**：升级前的消息是九元组（没有 action 一位），消费侧按 `allow` 兜底；
旧整机消息（无 `batch_id/policies`）仍按整机 `sync_device` 处理。**新 wire 仅新 consumer 认识**，
滚动升级前必须停 worker、清空 `access_flow` 队列与 `access_flow_stream` 再一起上线（否则旧
consumer 会把新 `flows` 里的 policy_pk 列表当上下文遍历崩掉）；2026-12 的策略增量消息
（`mode` / `delta` / `signatures` 字段）同理，旧 consumer 还会把增量误当整机清数据。

### 任务名、任务类型与依赖方向

执行任务名（`settings.ACCESS_FLOW_TASK`）与 core 任务类型名
（`settings.ACCESS_FLOW_TASK_TYPE`）分开定义：

- configs 侧（`configs.trigger`）**不 import analysis**，只按类型名调
  `core.tasks.create_task(target_type="device", target_id=..., target_label=...)`，
  任务页因此可查；
- 类型由 `analysis/apps.py` 的 `ready()` 注册（`creatable=False`，不给用户手工建）；
- 装饰器 `name=` / `CELERY_TASK_ROUTES` 的 key 由
  `tests/analysis/test_access_flow_task.py` 与 `ACCESS_FLOW_TASK` 对账。

**改名 / 改 payload 的部署注意**：Redis 里未消费的旧名消息会 `Unknown task`；旧参数
（device_id）还可能被误当成 stage_id；wire 格式变更（分片批次/策略去重）同理。升级前停
worker 与 consumer、清空 `access_flow` 队列与 `access_flow_stream` 再滚动（2026-09 由
`ingest.rebuild_access_flows` 迁到 analysis 时也是这套动作）。

### 队列与消费者部署

`worker` 以 `-Q celery,access_flow --concurrency=2 --max-tasks-per-child=50` 一并消费
（子进程轮换回收 RSS，`CELERY_MAX_TASKS_PER_CHILD` 可覆盖）。曾为它单开过
`worker-access` 服务做故障域隔离，**已合并**：两条链皆低频，共享 2 个槽最坏是秒级排队，
而独占服务是 +677MB / +16 进程的常驻保费；队列本身保持独立，出现主链被饿死的实测证据时
再把独占服务加回来。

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

访问流是「celery 队列 → Redis Stream → 单写者 consumer」三段接力，任何一段卡死
（worker 挂了 / consumer OOM 循环 / 毒消息反复重投）都表现为**静默积压**——
2026-10 的实盘事故就是 Stream 里 47 条消息无人消化、consumer 反复 OOM 重启，外部没有任何信号。
本模块把三段的关键指标一次采出来，供四个出口共用：

- `manage.py queue`：人看表格 / `--json` 机器可读，超阈值退出码 1（可接 cron 告警）；
- `/api/analysis/queue-status/`：前端 Home 页的积压监控卡片、「任务监控 → 运行监控」页签的
  队列积压组，每 30s 轮询；
- `manage.py queue backlog`：积压**明细**（`collect_backlog`），回答「积压了哪些」；
- `/api/analysis/queue-backlog/`：积压明细的 HTTP 出口（同上 `collect_backlog`），供运行监控
  页签的队列积压表格取数；
- admin「运行监控」页（`/admin/analysis/runtimemonitor/`）：queue / redis / celery 三个采集
  模块一轮快照的服务端渲染，挂在 `RuntimeMonitor`（`CollectionRun` 的代理模型）changelist
  位置借侧栏入口，meta refresh 30s 自动刷新，只读、无自有数据表。

采集全是 O(1) 的 Redis 命令（LLEN / HLEN / XLEN / XINFO GROUPS / XPENDING 明细限量 50 条 /
GET），不碰 worker、不碰数据库，30s 轮询无压力。

| 指标 | 口径 |
|------|------|
| `queues` | 各 celery 队列的 LLEN——排队**未执行**的任务数 |
| `unacked` | `unacked` hash 的 HLEN——已取走未确认的**执行中**任务数（worker 死掉会滞留，是先行指标） |
| `stream.lag` | XINFO GROUPS 的 `lag`——从未投递给消费者的积压（真实待消费量） |
| `stream.pending` | PEL 条数——已投递未确认（含正在处理 + 卡住的） |
| `stream.top_pending` | 按重投次数排序的前 5 条——`deliveries` 高就是毒消息（反复失败不 ack、被 XAUTOCLAIM 反复捞回） |
| `heartbeat_age` | `access_flow:heartbeat` 距今秒数——consumer 活性的唯一外部信号 |

阈值默认值见 `DEFAULT_THRESHOLDS`（单队列 1000 / unacked 100 / lag 200 / PEL 50 /
重投 10 / 心跳 600s）。**Redis 不可达不抛异常**：返回 `redis_ok=False` + critical 告警——
监控自身炸掉比被监控对象炸掉更没意义。

`collect_backlog` 的三段：各队列 `LRANGE` 头部若干条（broker 消息是 JSON + base64 body，
解不动按原文截断）、PEL 逐条点名、`last-delivered` 之后的未投递部分（**不含**已消费
未 trim 的旧条目）。

### 运行监控页（前端 `/monitor/tasks?tab=status`）

前端「任务监控」页把任务列表 / 运行监控 / 定时任务收成三个页签，共用 `?tab=`
（`tasks` / `status` / `schedule`），旧路径 `/monitor/status`、`/monitor/schedule` 重定向
到这里。运行监控页签按组 30s 轮询四个接口：

| 组 | 数据来源 | 看什么 |
|----|---------|--------|
| Redis | `/api/analysis/redis-status/` | 服务自身健康：内存 / 命中率 / 连接 / 逐出与过期 |
| Celery | `/api/analysis/celery-status/` | 每个 worker 一行（并发 / 执行中 / 待执行 / 累计处理），展开看它声明消费的队列（含实时排队深度与头部消息抽屉）和任务明细 |
| 队列积压 | `queue-status` + `queue-backlog` | 各队列卡、链路卡（unacked / Stream lag / PEL / 消费者心跳）、Stream PEL 与未投递两张明细表 |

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
