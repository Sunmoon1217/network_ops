/** /api/dashboard/ 的响应包装（后端为兼容旧大屏保留的唯一例外）。 */
export interface Response<T = any> {
  status: number
  message: string
  result: T
  /** 仅链路 linechart 分支携带：脱敏后的 target label。 */
  meta?: DashboardLinkMeta | null
}

export type DashboardEnvelope<T = DashboardData[]> = Response<T>

/** DashboardMetric 的一行；value 是标量，list_value 是采集器写入的对象数组。 */
export interface DashboardData {
  id: number
  panel: string
  group: string
  name: string
  value: number | string | null
  list_value: any[]
}

export interface DashboardQuery {
  panel?: string
  group?: string
  name?: string
}

/** 后端从 Redis 链路缓存拼出的一个时间点：scope → subject → 峰值使用率。 */
export interface LinkPoint {
  time: string
  data: Record<string, Record<string, number | null>>
}

/** 大屏自有的链路图定义：每张图声明采集的 scope 列表（后端不再下发面板与 scope 分组）。 */
export interface LinkChartMeta {
  id: string
  label: string
  scopes: Array<{ slug: string; label: string }>
}

/** 链路类型：总览卡片按它聚合（与折线图的 scope 分组相互独立）。 */
export interface LinkTypeMeta {
  slug: string
  label: string
}

/** 一条链路的展示字段（后端不下发 host / ifname）。 */
export interface LinkTargetMeta {
  scope: string
  subject: string
  label: string
  link_type: string
  enabled: boolean
}

/** 链路健康度统计：超阈值（使用率 > 90%）采样占比换算，over / total 是对应采样数。 */
export interface LinkHealthStats {
  health: number | null
  over: number
  total: number
}

/** 链路健康度汇总（后端随缓存算好下发）：总量 + 按 link_type 分组。 */
export interface LinkHealthSummary extends LinkHealthStats {
  links: number
  by_type: Record<string, LinkHealthStats>
}

/** 链路 linechart 的 meta：停用过滤靠 targets；面板与 scope 分组由前端自有。 */
export interface DashboardLinkMeta {
  targets: LinkTargetMeta[]
  window_hours: number | null
  refreshed_at: string | null
  /** 采集侧随缓存算好的健康度汇总；缓存空壳（还没采到过）为 null。 */
  health: LinkHealthSummary | null
}

/** getLinkSeries() 的返回：数据行 + 展示配置。 */
export interface LinkSeries {
  rows: DashboardData[]
  meta: DashboardLinkMeta | null
}

/** devicestatus/<group>/cputop|memtop 的 top 项。 */
export interface DeviceTopItem {
  label: string
  value: number | null
}

/** inspection/<group>/list 的巡检统计行（统一巡检目标泛化后：主机 + 日均/峰值/样本数）。 */
export interface InspectItem {
  name: string
  avg: number | null
  max: number | null
  count: number
}

/** 大屏巡检物化行的分组名：三类明细与 InspectionTarget.topic 同字面值，dashboard_overview 为汇总。 */
export type InspectionGroup = 'dashboard_overview' | 'device' | 'dwdm' | 'ext_line'

/** inspection/<group>/summary 的概览值（后端汇总：样本总数 + 加权日均 + 全局峰值）。 */
export interface InspectionSummaryValue {
  avg: number | null
  max: number | null
  count: number
}

/** 巡检面板渲染单元：一个分组的明细 + 概览（前端按 group 并行拉取后聚合）。 */
export interface InspectionSection {
  group: InspectionGroup
  label: string
  items: InspectItem[]
  summary: InspectionSummaryValue | null
}

/** itsmtask/case/<case_no> 的原始工单行（外部接口原字段透传）。 */
export interface TicketItem {
  case_no: string
  title: string
  shenqing: string
  zhixing?: string
  shijian?: string
  status?: string | null
}

/** /api/dashboard/cabinets/ 投影出的机柜字段。 */
export interface DashboardCabinet {
  id: number
  name: string
  row: string
  total_u: number
  status: string
  room_name: string
  datacenter_name: string
}

/** /api/dashboard/cabinets/ 投影出的设备 U 位字段。 */
export interface DashboardCabinetDevice {
  id: number
  hostname: string
  cabinet: number
  u_position: number
  height: number
  management_address: string
  device_type: string
  device_type_display: string
}

export interface DashboardCabinets {
  cabinets: DashboardCabinet[]
  devices: DashboardCabinetDevice[]
}
