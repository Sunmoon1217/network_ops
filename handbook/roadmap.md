# 产品功能开发列表（AI 增强的资产与关系中枢）

> 来源：《AI 增强的资产与关系中枢：升级规划与能力蓝图》（2026-10 内部方案稿，HTML 方案稿原文由用户提供）。
> **蓝图定位**：资产与关系的权威源 + 运营流程起点；监控/日志是增强入口不是替代；AI 不独立成模块，以 MCP/工具网关嵌入各环节。
> **数据权威分工**：平台 = 资产/关系/配置意图权威；Zabbix = 运行时状态权威；MCP/工具网关只封装、不存数。
> 蓝图是长期方向，**实施范围以下面「现阶段目标与范围边界」为准**（2026-11 约定）；新需求先查路线图时，除判断归属任务与是否落在现阶段范围内，还要论证必要性与可行性，有更优方案先说明再实施（约定见 `AGENTS.md`「关键约定」）。

## 现阶段目标与范围边界（2026-11 约定）

本项目现阶段是**资产信息的录入与查询平台**，蓝图里的「运营流程起点」暂不落地。

| | 范围 |
|---|---|
| **做** | 信息录入：配置解析入库、Excel 导入、人工维护（含业务归属、关系登记）；信息查询：跨类型统一检索、关系查询、资产详情聚合 |
| **不做** | 资产完整生命周期管理（新增/变更/退役流程、状态机、审批、服务级别流程）、数据质量治理闭环、多源对账闭环、自动发现写回 |
| **外部平台联动** | 现阶段**只做查询（只读）**；**Zabbix 联动是后续阶段的写侧例外**，做监控平台统一管理（自动纳管、告警富化、状态回写），不受「只做查询」限制 |
| **AI / MCP** | 现阶段以查询辅助为主（自然语言查询、影响面 / 上下文报告），不提供写工具；Zabbix 写工具随后续联动阶段开放（operator + 审计 + `Resolve()` 确认） |
| **资产分类** | 资产 = 实物资产 + **软资产**（身份来自自身全局标识，设备只是部署位置之一）。设备内部功能（Vlan/Vrf/Interface/Route/ArpMac 等）、DCIM 位置维度、关系与元数据**不算资产**；软资产里域名 / 负载均衡服务优先从配置行归并，虚拟机 / 数据库实例 / 应用服务优先人工录入。完整分类见 [`assets.md`](assets.md)「资产分类边界」 |

### 对 T1–T18 / MCP 路线的范围裁剪

| 任务 | 现阶段处理 |
|---|---|
| T1 统一配置项体系 | **做**，去掉「生命周期」：保留 ci_id / 类型 / 标签 / 公共属性上收 + 新增 1 类实物资产（物理机）与 3 类软资产（虚拟机 / 数据库实例 / 应用服务）。资产分类边界见 [`assets.md`](assets.md) |
| T2 业务归属 | **跳过**（本轮跳过、T3 先行；业务系统 / 负责人 / 部门 / 环境 / 服务级别作为录入字段，不接流程） |
| T3 统一关系表 | **做**（六类关系登记与查询，只存 ci_id + 关系类型） |
| T4 现有资产纳入统一 CI | **做**（现有 43 张模型零改动；**新增 `DomainAsset` / `LoadBalancerService` 两张 `_CIExtension` 扩展表**承载域名 / LB 归并结果，归一键 FQDN / `VIP#port`、跨设备去重、增量 upsert、列表 SQL 分页；域名 / LB 优先归并、其余软资产优先人工录入；DCIM 算位置不进 CI、设备内部功能只作明细不进 CI）。方案见 [`assets.md`](assets.md)「软资产归并（T4）」 |
| T5 Zabbix 标签锚点 | **后续阶段做**（监控主机标签写入 ci_id，为自动纳管铺路，T15 前置） |
| T6 统一资产目录 | **做**（检索 / 筛选 / 导出 / 批量维护中的录入与查询部分） |
| T7 关系图谱与业务视图 | **做**（只读视图） |
| T8 资产健康与数据质量治理 | **不做**（治理闭环 / 多源对账 / 漂移冲突闭环超范围） |
| T9 容量与成本视图 | **暂缓**（查询增强，优先级低） |
| T10 AI 基础设施 | 网关三件套已完成；Dify / 向量库 / 脱敏按「查询辅助」推进；写工具随 Zabbix 联动阶段开放 |
| T11 统一查询与排障入口 | **做**（详情页聚合 + 只读日志 / 监控入口） |
| T12 SLS 日志集成 | **只做查询**（详情页直查日志）；「日志反哺数据质量」不做 |
| T13 混合云资源管理 | **只做清单录入与查询**，云资源写操作不做 |
| T14 首批 AI 场景 | **只做查询类**（自然语言查询、日志摘要、关系推断） |
| T15 Zabbix 通用联动 | **后续阶段做，含写侧**：自动纳管（ci_id 写标签、按类型路由实例）、告警富化（携带负责人 / 业务 / 位置 / 最近变更）、状态回写（独立监控状态字段 + 定时对账）、统一视图与跨域影响分析 |
| T16 多 Zabbix 实例治理 | **后续阶段做**：CI↔实例↔host_id 映射、孤儿主机 / 缺失监控 / 状态不一致对账、实例职责边界 |
| T17 按资源类型运行时增强 | **现阶段只做只读部分**（动态拓扑查询、影响分析）；运行时状态增强随 T15 后续阶段 |
| T18 AI 深化 | **只做报告类**（根因诊断、影响面报告）；容量预测 / 成本优化建议暂缓 |
| MCP zabbix 域写工具 | **后续阶段做**：读先行（告警 / 状态 / 对账）→ 写（纳管 / 回写，operator + 审计 + SDK `Resolve()` 人工确认） |

> 硬约束 1 里的 **ci_id 锚点既是现阶段基础，也是 T15 自动纳管的前置**；「运营流程起点」类目标暂缓，**Zabbix 联动（自动纳管 / 告警富化 / 状态回写）是后续明确阶段，不裁剪**。

## 现状基线（截至 2026-11，已完成）

- [x] 资产与配置模型 + REST API：基础资产（DCIM / 设备台账 / IPAM / CI 台账 / 关系 / 软资产扩展表）在 `apps/assets/models/`，配置行家族 26 张表在 `apps/configs/`（`ConfigBase` 25 子类 + `DeviceConfig`）；Excel 导入在 `apps/ingest/device_import.py`
- [x] 配置采集解析入库管道：`apps/core/repo.py`（每台设备一个独立 git 仓库）→ `apps/configs/parsers`（TTP 解析）→ `apps/configs/savers`（写库）；三阶段编排在 `apps/ingest/`
- [x] 分析域（`apps/analysis/`）：路径追踪、访问流、互联网资产分析、分组查询（groups/firewall、lb_chain、groups/ltm、groups/gslb、groups/common）
- [x] 运行态巡检雏形：queue/celery/redis 三 monitor（`apps/analysis/{queue,celery,redis}_monitor.py` + `/api/analysis/queue-status/`）
- [x] 阿里云接入雏形（通道在 `core/integrations/aliyun/`、缓存表在 `apps/assets/models/cloud.py`；无 api/）
- [x] MCP：`netops/asgi.py` 挂 `/mcp`（Streamable HTTP，官方 SDK 2.x）+ `netops/mcp.py`（路径分发 / **匿名**限流 / 关闭时 404）+ 根目录 `llmtools/`（注册表 + `entities.py` 六个通用工具 + `domains/network/` 实体与边声明）

## 阶段一：补信息基础（数据层，其余一切的前提）

| # | 任务 | 要点 | 模块指针 | 状态 |
|---|------|------|----------|------|
| T1 | 统一配置项体系 | ci_id / 类型 / 标签（**现阶段去生命周期**，见范围边界）；新增**物理机（实物）、虚拟机 / 数据库实例 / 应用服务（软资产）** CI 类型；公共属性上收、专属属性留类型扩展 | `apps/assets/models/ci.py` + 0031 迁移 | 已完成（主表 + 4 类扩展；`CIType` 收敛为 9 类资产，资产分类边界见 [`assets.md`](assets.md)） |
| T2 | 业务归属 | 业务系统、负责人/团队、部门、环境（生产/测试/灾备）、服务级别 | assets 新模型；`ServerOwner` 演进；`device_import.py` 扩展 | 暂缓（本轮跳过，T3 先行） |
| T3 | 统一关系表 | 六类跨类型关系：runs_on / depends_on / deployed_on / connected_to / located_in / member_of；**只存 ci_id + 关系类型**；上级归属只存最近一跳；现有专用外键/M2M 保留为强约束 | `apps/assets/models/relations.py` + 0032 迁移 | 已完成（六类关系登记与查询） |
| T4 | 现有资产纳入统一 CI | ① **现有 43 张模型零改动**：配置行保持权威、DCIM 算位置维度不进 CI、设备内部功能（Vlan/Vrf/Interface/Route/ArpMac 等）只作资产明细；② **新增 2 张 `_CIExtension` 扩展表**：`DomainAsset`（`DOMAIN`，归一键 FQDN）与 `LoadBalancerService`（`LOAD_BALANCER_SERVICE`，归一键 `VIP#port`），承载 `GtmWideip` / `LtmVirtualServer` 的跨设备归并结果，增量 upsert、列表读主表 SQL 分页（换页零全量重算）；③ 补 ci_id、监控与日志引用；④ 存量资产（`Device` / `IPAddress` / `Subnet`）登记进 CI 主表还是由 T6 union 接入，开工时定。完整方案见 [`assets.md`](assets.md)「软资产归并（T4）」 | `apps/assets/models/soft_assets.py`（2 张扩展表，0034）+ `configs/services/softasset/build.py`（归并计算）+ `configs/services/softasset/sync.py`（编排：单事务 + 咨询锁）+ `assets/services/softasset.py`（落库）+ `configs` 的 `sync_soft_assets` 命令 + 只读 api + 前端两页 + `configs/signals.py` 自动刷新 + `configs/services/asset_evidence.py`（证据链：资产页展开反查配置行全参数） | 进行中（软资产链路、两页与自动刷新已建；存量资产已登记 —— `CIObjectLink` + `register_assets`，0035；监控引用未做）。2026-11 资产/配置分域后：**算在 configs、写在 assets、编排留在 configs** |
| T5 | Zabbix 标签锚点 | 监控主机标签写入 ci_id（AI 与联动的基础锚点） | 运维动作，T15 前置 | 未开始 |

## 阶段二：做强自身功能

| # | 任务 | 要点 | 模块指针 | 状态 |
|---|------|------|----------|------|
| T6 | 统一资产目录 | 多类型资源统一检索/筛选/导出/批量维护，按类型/业务/环境/位置多维浏览 | assets api + 前端 | 未开始 |
| T7 | 关系图谱与业务视图 | 任意 CI 上下游、多跳链路可视化；按业务/部门/环境聚合；"谁依赖谁"与影响路径 | `apps/analysis/`（path_tracer 基础）+ 新关系 API + 前端 | 未开始 |
| T8 | 资产健康与数据质量治理 | 孤儿资源/缺负责人/未登记 IP/过期未退役识别；多源对账（云/自动发现/监控/日志）；漂移冲突清单与闭环 | 新管理命令 + API | 未开始 |
| T9 | 容量与成本视图 | 机柜 U 位/机房空间、IP 利用率（SubnetUsageLog）、云规格分布、低负载闲置识别、扩容/采购依据 | assets IPAM + 云资源缓存 | 未开始 |
| T10 | AI 基础设施 | MCP 工具网关三件套（**鉴权/限流/审计**）+ Dify 工作流 + 向量库（手册/预案/历史故障）+ 按角色字段级脱敏 | `netops/mcp.py`（匿名限流）、`llmtools/`（工具面）、Dify 待接 | 进行中（限流与工具面已建；**鉴权与审计未落地**——`/mcp` 出口当前匿名、无 `McpToolCall` 表；Dify/向量库/脱敏 未做） |

## 阶段三：查询与混合云增强

| # | 任务 | 要点 | 模块指针 | 状态 |
|---|------|------|----------|------|
| T11 | 统一查询与排障入口 | 资产详情页聚合：属性+关系+归属+监控摘要+日志入口；告警一键看上下文 | 前端详情页 + analysis | 未开始 |
| T12 | SLS 日志集成 | CI ↔ SLS Project/Logstore/查询模板登记；详情页直查日志；从日志提取 IP/主机名反哺数据质量 | cloud（aliyun-sls SDK 依赖已有） | 进行中（Project/Logstore/查询模板登记表 + 查询接口 + 前端查询页；CI↔SLS 关联与日志反哺未做） |
| T13 | 混合云资源管理 | 云资源入 CI、云内关系（VPC⊃VSwitch⊃ECS/SLB）、云-本地专线/VPN 关系、云清单与成本视图 | `apps/assets/models/cloud.py` + `apps/configs/models/cloud_lb.py` + `core/integrations/aliyun/` | 进行中（VPC/VSwitch/路由表缓存 ✅；阿里云 SLB 实例/监听+协议参数/修饰对象（TLS 策略·ACL·证书）/服务器组（含主备）/后端 ✅ → 软资产） |
| T14 | 首批 AI 场景 | 自然语言查询、日志摘要、关系推断（Dify 工作流消费 MCP 工具） | MCP 工具域 + Dify | 未开始 |

## 阶段四：Zabbix 联动与 AI 深化

| # | 任务 | 要点 | 模块指针 | 状态 |
|---|------|------|----------|------|
| T15 | Zabbix 通用联动 | 自动纳管（按类型路由到实例、ci_id 写标签）、告警富化（携带负责人/业务/位置/最近变更）、状态回写（独立监控状态字段+定时对账）、统一视图与跨域影响分析 | 新 zabbix 接入模块 | 未开始 |
| T16 | 多 Zabbix 实例治理 | CI↔实例↔host_id 映射、孤儿主机/缺失监控/状态不一致对账、实例职责边界（类型/机房/业务/环境） | 同上 | 未开始 |
| T17 | 按资源类型运行时增强 | 网络设备（接口/邻居/流量→动态拓扑）、物理机（硬件→机房健康）、虚拟机（runs_on→宿主机影响分析）、数据库（depends_on→应用影响）、应用（业务健康度/SLA）、云（混合云联动） | 同上 | 未开始 |
| T18 | AI 深化 | 告警语义级二次收敛、根因诊断、影响面报告、容量趋势预测、云成本优化建议 | Dify + 向量库 + MCP | 未开始 |

## MCP 工具域路线（T10/T14 的工具面，近期可执行）

- [x] 骨架：`netops/mcp_server.py` 根单例 + `@mcp.tool()` import 即注册（对齐 Django admin 惯用法）
- [x] assets 域：`search_devices` / `get_device` / `list_device_groups`（`apps/assets/mcp/tools.py`）
- [x] **接线**（2026-11；2026-12 起 `/mcp` 随 nginx 移除改为 app 直接对外）：`netops/asgi.py` 挂 `/mcp`（Streamable HTTP，官方 SDK 2.x）+ `McpGatewayMiddleware`（路径分发、`MCP_ENABLED` 开关、关闭时明确 404）。**出口当前是匿名的**——不验身份，只按客户端 IP 限流（`netops/mcp.py` 抬头有明确说明）；写侧工具开放前必须先补鉴权
- [~] **治理**（2026-11）：Redis 限流（`MCP_RATE_LIMIT_PER_MINUTE`，Redis 不可用时 fail-open）+ 工具清单对账测试（`tests/mcp/test_tool_registry.py` 快照）已落地；**`McpToolCall` 审计表未落地**——2026-11-16 复核全仓搜不到该模型（core 只有 User / Token / UserPreference / Task / Stage）
- [ ] ingest 域：`config_*`（配置历史/diff/parser 清单，config_repo 现成能力直接包）
- [ ] analysis 域：关系遍历、影响路径、路径追踪
- [ ] 阿里云：`aliyun_*`（VPC/VSwitch/SLB 清单、混合云关系）
- [ ] zabbix 域：读先行（告警/状态/对账）→ 写（纳管/回写，**operator + 审计 + SDK Resolve() 人工确认**）

## 硬约束与坑（蓝图点名 + 本仓实测）

1. **AI 能力上限 = 数据质量 × ci_id 锚点 × SLS 查询模板 × 网关权限设计**——底层设施可先行，数据补齐必须同步。
2. 写工具规矩：operator 角色 + 审计先行 + `Resolve()` 对话式确认；敏感字段（账号密码）永不出工具输出。
3. 部署两件：`pyproject/uv.lock` 变更须**重建 Dockerfile.base**；`GUNICORN_WORKERS=1`（旧协议 MCP 会话绑 worker；`/mcp` 已直连无反代，SSE 长连接由 UvicornWorker 自管）。
4. 工具名是全局平面命名空间：按域前缀（`config_*`/`aliyun_*`/`zabbix_*`）防撞名。
5. 输出契约用 TypedDict（否则无结构化输出）；`DeviceInfo` 与 `DeviceSerializer` 字段一一对应，序列化器改动要同步。
6. 新域接入两步：`apps/<域>/mcp/tools.py` 顶层 `@mcp.tool()` → 调用方（asgi/测试）import；`netops/mcp_server.py` 严禁反向 import 域工具模块（防循环）。
