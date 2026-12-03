/** 巡检全局配置（/api/analysis/inspection-config/）：时间点 + 每天采集时段 + 保留天数 */
export interface InspectionConfig {
  schedule_hour: number
  schedule_minute: number
  /** HH:MM:SS */
  window_start: string
  /** HH:MM:SS */
  window_end: string
  /** 历史保留天数，0 = 永久保留 */
  retention_days: number
  last_dispatch_date: string | null
  updated_at: string
}

export interface InspectionConfigPayload {
  schedule_hour: number
  schedule_minute: number
  window_start: string
  window_end: string
  retention_days: number
}

/** 统一巡检目标（/api/analysis/inspection-targets/）：一行 = 主题 + 主机 + 一组监控项 */
export interface InspectionTarget {
  id: number
  topic: string
  /** 主机参数（Zabbix 主机名等） */
  host_param: string
  /** 主机参数对应的 hostid 缓存；留空时采集器按参数自动解析并回写 */
  hostid: string
  /** 监控项参数（名称 / key 关键词） */
  item_param: string
  /** 监控项 ID 缓存；留空时采集器按参数自动解析并回写 */
  itemids: string[]
  enabled: boolean
  updated_at: string
}

/** 巡检目标的新建 / 编辑提交体 */
export interface InspectionTargetPayload {
  topic: string
  host_param: string
  item_param: string
  itemids: string[]
  enabled: boolean
}

/** 巡检批次（/api/analysis/inspection-runs/）：每日一条，数据新鲜度来源 */
export interface InspectionRun {
  id: number
  date: string
  status: 'success' | 'failed'
  target_count: number
  sample_count: number
  error: string
  started_at: string
  finished_at: string | null
}

/** 巡检日统计（/api/analysis/inspection-metrics/）：目标一天一行 */
export interface InspectionMetric {
  id: number
  target: number
  topic: string
  item_param: string
  host: string
  date: string
  avg: number | null
  max: number | null
  min: number | null
  samples: number
}

/** 巡检历史明细（/api/analysis/inspection-samples/）：目标监控项的原始样本 */
export interface InspectionSample {
  id: number
  target: number
  topic: string
  host_param: string
  date: string
  itemid: string
  /** 采样时刻（unix 秒） */
  clock: number
  value: number
}

/** 巡检日统计概览（inspection-metrics/summary/） */
export interface InspectionSummary {
  date: string | null
  target_count: number
  avg: number | null
  top: { name: string; max: number | null }[]
}
