/**
 * 表格 tableKey 注册表 —— 前端唯一的命名空间事实源（tableKey 约定文件）。
 *
 * 契约边界：后端 `/api/me/preferences/` 只是「按用户存取的不透明 JSON KV」，
 * 从不解析 key/value —— 所以约定全部在前端：**key 必须全局唯一、一页多表各占一条**，
 * 撞车的后果是两张表互相覆盖列宽（谁后写谁赢）。
 *
 * 命名：`<路由顶级域>.<路径余段>[.<表区分>]`，全小写、词沿用路由/文件名；
 * 单表页面不加后缀（`ipam.tags`），一页多表才加（`devices.baseline.snmp`），
 * 同页内嵌面板以前缀挂父页面（`config.policy.access-flows`）。
 *
 * 接入三件套（缺一不可，只写第一行等于没接）：
 *   1. `const { widthFor, onHeaderDragend } = useTablePrefs(TABLE_KEYS.xxx)`
 *   2. `<DataTable ... @header-dragend="onHeaderDragend">`
 *   3. `<el-table-column :width="widthFor('prop', 默认宽)">`（无 prop 的列必须给 `column-key`）
 *
 * 表格 key 一旦有用户存过就**不要直接改**：改名走下面的 `TABLE_KEY_RENAMES`
 * 登记旧 → 新，读端自动回退旧键，用户已存宽度不丢；迁移期结束后删掉条目即可。
 *
 * 标注「预留」的条目尚未接入页面，不产生任何数据，仅供接入时取用、防止另行起名撞车。
 */
export const TABLE_KEYS = {
  // ── devices ──────────────────────────────────────────────
  deviceList: 'devices.list', // 设备列表（/devices）
  deviceAccounts: 'devices.accounts', // 设备账号（/devices/accounts）
  deviceInterfaces: 'devices.interfaces', // 接口（/devices/interfaces）
  deviceVlans: 'devices.vlans', // VLAN（/devices/vlans）预留
  deviceParsers: 'devices.parsers', // 解析器模板（/devices/parsers）预留
  baselineSnmp: 'devices.baseline.snmp', // 基线 SNMP tab 预留
  baselineNtp: 'devices.baseline.ntp', // 基线 NTP tab 预留
  baselineSyslog: 'devices.baseline.syslog', // 基线 Syslog tab 预留

  // ── config ───────────────────────────────────────────────
  slbVirtualServers: 'config.slb.virtual-servers', // SLB 虚拟服务器 预留
  slbPools: 'config.slb.pools', // SLB 池 预留
  gslbWideips: 'config.gslb.wideips', // GSLB WideIP 预留
  gslbPools: 'config.gslb.pools', // GSLB 池 预留
  firewall: 'config.firewall', // NAT 规则（/config/firewall，单表）预留
  firewallPolicy: 'config.policy', // 安全策略（/config/policy 主表）预留
  accessFlows: 'config.policy.access-flows', // 访问流（policy 页内嵌面板）预留
  routingTable: 'config.routing-table', // 路由表 预留
  arpMac: 'config.arp-mac', // ARP/MAC 预留

  // 云平台 SLB（/config/cloud-lb）：一页四表，实例是主表
  cloudLbInstances: 'config.cloud-lb.instances',
  cloudLbListeners: 'config.cloud-lb.listeners',
  cloudLbServerGroups: 'config.cloud-lb.server-groups',
  cloudLbProfiles: 'config.cloud-lb.profiles',

  // ── asset ────────────────────────────────────────────────
  assetDomains: 'asset.domains', // 域名资产（/asset/domain）
  assetLoadBalancers: 'asset.load-balancers', // 负载均衡资产（/asset/load-balancer）

  // ── ipam ─────────────────────────────────────────────────
  cloudVpcRouteTables: 'ipam.cloud-route-tables', // 云路由表（/asset/cloud-network）
  cloudVpcSwitches: 'ipam.cloud-vswitches', // 云交换机（同页）
  ipamSubnets: 'ipam.subnets', // 网段（/ipam/subnets）预留
  ipamAddresses: 'ipam.ip-addresses', // IP 地址 预留
  ipamTags: 'ipam.tags', // 标签 预留

  // ── docs ─────────────────────────────────────────────────
  docsKnowledge: 'docs.knowledge', // 知识库文档列表（/docs/knowledge）

  // ── tasks ────────────────────────────────────────────────
  taskList: 'tasks.list', // 任务列表 主表 预留
  taskStages: 'tasks.stages', // 任务详情展开的阶段表 预留
  taskFailures: 'tasks.failures', // 周期任务错误聚合表 预留
  monitorWorkers: 'tasks.monitor.workers', // 运行监控·Celery worker 表
  monitorActive: 'tasks.monitor.active', // 运行监控·执行中任务表
  monitorPending: 'tasks.monitor.pending', // 运行监控·待执行任务表
  monitorWorkerTasks: 'tasks.monitor.worker-tasks', // 运行监控·按 worker 分组的待处理任务表（多表共享同结构偏好）
  monitorCompleted: 'tasks.monitor.completed', // 运行监控·最近完成任务表
  monitorQueueMsgs: 'tasks.monitor.queue-msgs', // 运行监控·celery 队列排队消息表
  monitorStreamPending: 'tasks.monitor.stream-pending', // 运行监控·Stream PEL 待确认明细表
  monitorStreamUndelivered: 'tasks.monitor.stream-undelivered', // 运行监控·Stream 未投递积压表
  scheduleTasks: 'tasks.schedule', // 定时任务目录（/monitor/schedule）

  // ── overview ─────────────────────────────────────────────
  overviewAlarms: 'overview.alarms', // 告警记录（/overview/alarms）

  // ── tools ────────────────────────────────────────────────
  dnsQuery: 'tools.dns-query', // DNS 查询·分组结果 预留
  dnsQueryBatch: 'tools.dns-query.batch', // DNS 查询·批量明细 预留
  slsQuery: 'tools.sls-query', // SLS 日志查询·结果
  internetAsset: 'tools.internet-asset', // 互联网资产路径 预留
  parserMapping: 'tools.parser-mapping.parsers', // 解析器映射主表 预留
  parserMappingMissing: 'tools.parser-mapping.missing-producers', // 契约缺口表 预留
  inspectionMetrics: 'tools.inspection.metrics', // 巡检·日统计
  inspectionSamples: 'tools.inspection.samples', // 巡检·历史明细
  inspectionRuns: 'tools.inspection.runs', // 巡检·巡检批次
  inspectionTargets: 'tools.inspection.targets', // 巡检·统一巡检目标
  spreadsheetList: 'docs.spreadsheet', // 电子表格·工作簿列表（/docs/spreadsheet）
  spreadsheetGrid: 'docs.spreadsheet.grid', // 电子表格·网格（动态列：列键 s<表序>c<列序>，列只追加不删插故键稳定）
  // 拓扑的 DeviceSelector 是弹窗选择列表，列宽偏好价值低，刻意不注册。
} as const

/**
 * 表格 key 改名登记：**旧 key → 新 key**。
 * 读端在新键还没有数据时回退读旧键，用户已存列宽不丢；首次拖动即整体迁移到新键。
 * 键值都必须是字符串；旧键故意不查 `TABLE_KEYS`（它已从注册表移除）。
 */
export const TABLE_KEY_RENAMES: Record<string, (typeof TABLE_KEYS)[keyof typeof TABLE_KEYS]> = {
  // 表格编辑器移入「文档」菜单（/tools/spreadsheet → /docs/spreadsheet），key 随路由改名
  'tools.spreadsheet': TABLE_KEYS.spreadsheetList,
  'tools.spreadsheet.grid': TABLE_KEYS.spreadsheetGrid,
  // 毒消息表并入更详细的 Stream PEL 明细（含设备名），key 随之改名
  'tasks.monitor.top-pending': TABLE_KEYS.monitorStreamPending,
}
