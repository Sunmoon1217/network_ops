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
- **缓存是进程级的函数属性**：`_subnet_cache` / `_route_cache` 挂在函数对象上，
  `trace_path` 每次入口清路由缓存、子网缓存保留（测试用 `_clear_*_cache` 手动清）。
- **NAT 端口解析要跳过占位行**：同名服务允许多行端口定义，`any` 占位行的 `port` 是空串，
  `first()` 恰好命中占位就会把存在的端口答成 `None`——所以排除空 port 后按 pk 取首个。
- **LB 后端查询**：`queryset` 与最终实例分开命名，避免类型检查器把后面那个 Optional
  实例当成 QuerySet。

## 二、策略展开（`policy_expand.py`）

一条策略的三个维度是笛卡尔积（7×7×7 ≈ 343 行/策略），但**同一条访问流可能出现在多台
设备、多条策略上**——所以唯一键是归一化后的**十元组**（源 ip/prefix/range_end + 目的
三段 + protocol/port/port2 + **action**），`(device_id, policy_pk)` 作为上下文聚进同一行
的 `contexts`。同五元组被 allow 与 deny 命中时是**两行**（键里含 action，天然分开）。

`contexts` 的键语义（别改坏）：

- 键带的是**策略主键**而不是内容——同一台设备上内容重复的两条策略各占一个键、互不覆盖，
  这正是「设备内重复策略 / 多开」审计的数据来源；
- 重跑/重放时同键覆盖（策略改内容会更新），不同键各自保留，幂等；
- 摘除按设备前缀（`f"{device_id}:"`）整体剥离，带冒号是为了不让 `"1:"` 误伤 `"11:x"`。

写库方式是**先查后合并 + bulk_create/bulk_update**（不是 `update_or_create`——逐行往返
在万级策略下不可用）。这条路径**只给单写者用**（见下一节），所以不需要 ON CONFLICT / 行锁。

几个容易忽略的归一规则：

- 地址维度的「任意」哨兵是 `("0.0.0.0", 0, "")`，与显式 `0.0.0.0/0` 同键——语义相同；
- range 没有前缀语义，`prefix` 固定 0，区分度靠 `range_end` 非空；
- 空地址组（PolicySaver 的占位记录、或还没填内容）按 **any** 处理——宁可保守标成
  「任意」也不静默丢掉整条策略；
- `action` 在键里再兜一次底（`allow/deny` 小写）：模型 choices 管不到没走序列化器的手工数据；
- `port` 空即空串（非 NULL，参与唯一约束），纯数字去前导零（`080 == 80`），
  `port2 == port` 时归一成空串（`80-80` 就是单端口）。

### 同步语义（`sync_device`）

`sync_device` = 先合并写入、再摘残留上下文，整段一个事务：

- 重放同一批数据时两步都是空操作（**真幂等**，行 pk 不抖动、`created` 不虚高）；
- 策略改了则是新键并入、旧键残留被摘掉；
- 中途失败不会留下「合了一半」的残局；
- 判据必须是**行键（十元组）**而不是 context 键：同一条策略的 context 会出现在它笛卡尔积
  的每一行上，策略换了地址后旧行与本批是同一个 `(设备, 策略)` 键、行却不同，按 context
  键保留就漏摘了。

## 三、访问流链路

```
configs.trigger（配置保存，事务提交后建 core.Task：access_flow_rebuild）
     │
celery worker（analysis.run_access_flow_rebuild_stage，队列 access_flow，多进程并行）
    展开一台设备的策略 ──XADD──> access_flow_stream
                                      │
access_flow_consumer（独立进程，**唯一**写 AccessFlow 的人）
    XREADGROUP → 摘旧上下文 + 合并入库（一个事务）→ 入库成功才 XACK
```

### 为什么单写者

并行**展开**没问题，冲突都在**写库**：同一条访问流可能被多台设备的策略命中，多个进程
同时「先查后合并」会互相覆盖 `contexts`。只有一个进程写，就能沿用先查后合并 + bulk，
而不需要 ON CONFLICT / 行锁；代价是入库吞吐上限取决于这一个进程（单条毫秒级，够用）。

**消费者只能跑一个实例**：消费者组会把消息摊给多个成员，多起一个就变成多写者，
「先查后合并」的前提就没了。compose 里的 `access-flow-consumer` 就是这一个。

### 恢复语义

`XACK` 在事务提交**之后**：消费者崩溃时消息留在 PEL，重启后由 `XAUTOCLAIM` 接管重投
（空闲 60s 才接管，避免抢正在处理的批次），而 `handle_message` 幂等（dict 覆盖 + 冗余
数组按最终状态重算），重放不脏数据。处理失败**不 ack**：留在 PEL 等下一轮收尸，
失败在日志里持续可见。

**重投到阈值判死**（运行时参数 `ACCESS_FLOW_MAX_DELIVERIES`，默认 20，后台「运行时参数」可改）：处理**之前**查 XPENDING，
投递次数达标就 `XACK + XDEL` 并打 `critical` 点名设备。原因是超大载荷 OOM 是 SIGKILL，
进程进不了 `except`，只有处理前检查能断掉「重投 → 打挂 → 重启 → 再重投」死循环
（2026-10 事故与 2026-11 复发都是这个形态）。判死丢的只是派生缓存快照，需要时
`manage.py rebuild_access_flows --device <H>` 重建；阈值刻意**大于**监控告警线
`max_deliveries=10`，先报警留人工处置窗口。生产侧 `publish` 对 ≥5MB 载荷打 warning，
直接点名内存大户设备。

### 生产者侧（`tasks.py`）

- 是 `core.Task` 的**单阶段任务**（类型 `access_flow_rebuild`）：每次配置保存建一条，
  任务页能看到排队 / 运行 / 失败与原因；Task 成功只代表**已投递到 Stream**，入库仍由
  consumer 完成，重试耗尽才把 Task 收尾为失败；
- 只做展开与投递，**不写库**；路由到独立队列 `access_flow`；
- 任务级 `acks_late` + `reject_on_worker_lost`：worker 崩溃/被杀时任务重回队列；
- **背压**：`backlog() > get_setting("ACCESS_FLOW_MAX_QUEUE")`（运行时参数，默认 500）就
  `self.retry(countdown=2)` 让路——
  **绝不在任务里 sleep**，那会占死 worker 进程，执行队列的进程全被占住就整池瘫痪；
- **同设备互斥**：`device_lock` 用 `blocking=False`，拿不到立刻重试（等待同样是占死进程）；
- `max_retries=150` × 2s ≈ 5 分钟上限：队列持续堵塞时必须以可见的 FAILURE 收场，
  不能无限重试把问题埋掉。

### 关键参数与坑

| 项 | 值 | 理由 |
|----|-----|------|
| `socket_timeout` | 10s | **必须 > 消费端 `XREADGROUP` 的 `block`（5s）**：两者相等时 stream 一空，服务端阻塞满 5s 才回包、客户端 5s 就断读，每轮必抛 TimeoutError（实测消费循环空转 32 次/6 分钟） |
| `decode_responses` | `False` | 消息体按 bytes 处理；**凡读响应做比较/拼接/展示都要过 `as_str()`**——组名是 bytes 时与 str 常量比较恒为 False，`str(bytes)` 又会拼出 `"b'...'"` 伪 ID（喂给 XRANGE 报错） |
| Stream `maxlen` | `ACCESS_FLOW_MAX_QUEUE * 4` | 背压是主动限流，maxlen 是爆内存的最后防线（值为运行时参数，消费/生产侧每次现读） |
| 心跳 TTL | 300s | 每轮循环**开头**盖章（不能等 `XREADGROUP` 成功：读超时走 except 也该盖章，否则持续失败会让心跳停更、把活着的进程判死） |
| 设备锁 | 600s | 超时后 Redis 自动释放，`release()` 失败只告警 |
| consumer `--count` | 10 | 单轮内存上界：一条消息 = 一台设备整机快照，最坏几十 MB；处理循环弹出即释放 |
| `ACCESS_FLOW_MAX_DELIVERIES` | 20 | 毒消息判死阈值（运行时参数），必须大于监控告警线 10 |
| worker `--max-tasks-per-child` | 50 | 子进程按任务数轮换；大设备展开留下的 RSS 不会归还，长期不轮换会持续上涨 |

**积压口径是 `XINFO GROUPS` 的 `lag`，不是 XLEN**：XACK 不删条目，已消费的会一直躺到
maxlen trim 才走——用 XLEN 会把「消化完了但条目还躺着」误判成积压，阈值调低后必然误触发。
Redis 不可达时 `backlog()` 返回 0（不背压）：真正的失败会在随后的加锁/投递处暴露并转成重试。

**兼容旧 wire 格式**：升级前的消息是九元组（没有 action 一位），消费侧按 `allow` 兜底，
否则 `key[9]` 直接 IndexError 崩掉 consumer；deny 混行由下一次 rebuild 的 `sync_device` 拆正。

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
（device_id）还可能被误当成 stage_id。升级前停 worker、清空 `access_flow` 队列再滚动
（2026-09 由 `ingest.rebuild_access_flows` 迁到 analysis 时也是这套动作）。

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

**2026-12 起资产驱动**：域名清单与归一键（FQDN）来自 `assets.DomainAsset`
（`sync_soft_assets` 从 GTM 配置行归并产出），不再按 GSLB 设备触发分析。
`GET /api/analysis/internet-analysis/domains/<pk>/chain/` 在资产页展开时**现算**
单个域名的链路——只涉及该 FQDN 的少量配置行，无需缓存；导出
`GET /api/analysis/internet-analysis/export/` 按域名资产列表同款过滤参数
（search / device / inconsistent）一次解析全部，全量复用一个 `_AssetIndex`。
原先按设备分析的 `InternetAnalysis` 缓存表与 `analyze` 端点已删。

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
  含义唯一且紧凑。前端 `internet-asset.vue` 的 `TARGET_SEPARATOR` 与后端保持一致。

### 负责人列

按链路**最后的 IP** 反查 `ServerOwner`，回退顺序是
`slb_member_address → llb_member_address → gtm_ip`（见 `_final_ip`）。匹配前两边都过
`_normalize_ip`，否则 `2001:DB8::1` 与压缩写法对不上。负责人在 `build_path_rows` 出表时
**现查**（不落任何缓存），链路接口返回的每一行都带 `owner`——改了负责人展开即见，
前端不必再自己反查（2026-12 前的 `owners` 映射随客户端扁平化一并删除）。

### 扁平表与导出

一行 = 一条从域名到最终后端的完整链路。只保留 LLB / SLB 两级虚拟服务器与最后一跳的
服务器：**LLB 的池成员就是 SLB 的虚拟服务器**（同一份地址:端口），占两组列是重复的，
所以合并成 `LLB_VS` / `SLB_VS` / 服务器 三段。

导出是 openpyxl 后端生成 xlsx、前端只下载 Blob（与互联网资产分析同模式）。
**列序与前端 `slb.vue` / `gslb.vue` 的扁平列组手工保持一致**——表格渲染在前端、
导出在后端的两份扁平化并存是项目既定先例（见 internet-asset 的 `build_path_rows`），
改列时两边一起改。

互联网资产分析当前 7 列：域名 / LLB_VS地址#端口 / LLB_Rule规则 / SLB_VS地址#端口 /
SLB_Rule规则 / 服务器地址#端口 / 负责人。几个别顺手改坏的细节：

- **「服务器地址#端口」是链路最后一跳的池成员**：两级取 SLB 的、一级取 LLB 的，断链时回退到
  GTM 地址（见 `_final_target`）。有测试 `test_llb_member_equals_slb_virtual_server` 守这个前提。
- 行字典里仍保留 `llb_address` / `llb_port` / `slb_member_address` 这类**分列字段**（导出与展示时
  再按 `TARGET_SEPARATOR` 拼成 `地址#端口`）；`note` / `rtype` / `gtm_ip` 也仍在行里，只是不再
  出现在表格与导出中——`note` 还被前端用来算「已解析」条数，删列时别顺手删字段。
- `EXPORT_COLUMN_WIDTHS` 的条数必须与 `EXPORT_HEADERS` 相同（有测试守），列宽按序号用
  `get_column_letter` 生成，别写死 `"ABCDEFGHIJKLM"`。
- 分隔符是两端各一个常量（后端 `TARGET_SEPARATOR`、前端 `internet-asset.vue` 同名常量），
  改要一起改；有测试守「`#` 不可能出现在 IP 里、且能唯一切回」。
- 前端模板里**不要把 `row` 作为参数传给函数**（`serverTarget(row)`）：Element Plus 插槽给的
  `row` 是它自己的 `DefaultRow`，传给形参类型为 `PathRow` 的函数会 `vue-tsc` 报错；把拼好的值
  预先算进行字段（`llbTarget` / `slbTarget` / `serverTarget`）再读属性即可。

### 软资产全字段大表（internet-asset-soft，2026-12）

`GET /api/analysis/internet-analysis-soft/` 按域名资产同款过滤参数（search / device /
inconsistent）一次解析全部链路，扁平成「一行 = 一条完整链路」的全字段宽表（内存分页，
后端 `build_soft_rows` / `internet_analysis_soft`）。与 7 列链路表的差别：

- **LTM 三级同构列**：`l1_*` / `l2_*` / `l3_*`（LLB / SLB / 三级级联），列组 = 设备名 /
  VS名 / 地址 / 端口 / 掩码 / 协议 / 状态 / 源地址 / SNAT / 会话保持 / Profile / iRule /
  池名 / 池算法 / 池监控 / 成员名 / 成员地址 / 成员端口 + `matched`（是否级联到下一级）。
  深度上限与 `MAX_NESTED_DEPTH` 一致（`SOFT_LEVEL_COUNT`）。
- **终点语义修正**：`final_target` 按路径**最后一级**的池成员取（`final_type`：
  `server` 真实服务器 / `vs` 无成员的 VS 终点 / `gtm_vip` 断链回退），负责人按它反查——
  修掉了 7 列表「多层链路终点取中间 VS 地址、负责人跟着错位」的问题。
- **地址与端口合并**：`gtm_target` / `l{n}_target` / `l{n}_member_target` / `final_target`
  都是 `地址#端口`（分列字段仍保留）。
- **后端保留、前端不展示**的字段：CI（走域名资产列表接口）、各段设备名
  （`device_hostname`）、`is_active`、`mask`、`snat_type` / `snat_pool`。
- **负责人三列**：`owner` / `owner_hostname` / `owner_status`——`_load_owner_records`
  含停用记录（`owner_status=disabled`），与 7 列表只认 enabled 的口径不同。
- 前端页面 `frontend/src/netops/views/tools/internet-asset-soft.vue`
  （`/tools/internet-asset-soft`，菜单「域名资产关联关系查询（全字段）」；
  老页面 `/tools/internet-asset` 同批改名为「域名资产关联关系查询」，URL 不变）。
- **导出**：`GET /api/analysis/internet-analysis-soft/export/` 按同款过滤参数出
  xlsx，列序与页面展示列一致——表头 / 行值 / 列宽同出 `_build_soft_export_columns`
  一份 spec，加列不会漏设宽度；CI / 设备名 / is_active / mask / SNAT 不进导出
  （与展示口径一致，接口响应里仍保留）。
- **页面过滤器**：两个页面只挂 search（域名 / CI 标识）与「仅看配置不一致」——
  域名资产是软资产（归一键 FQDN），资产查询与设备无关，链路按 FQDN 跨设备解析
  全部部署；部署设备只是资产上的展示属性（老页「部署设备」列），不作为过滤维度。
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

- `manage.py queue_status`：人看表格 / `--json` 机器可读，超阈值退出码 1（可接 cron 告警）；
- `/api/analysis/queue-status/`：前端 Home 页的积压监控卡片、「任务监控 → 运行监控」页签的
  队列积压组，每 30s 轮询；
- `manage.py queue_backlog`：积压**明细**（`collect_backlog`），回答「积压了哪些」；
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
