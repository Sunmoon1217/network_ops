/** SLS 日志查询：登记项与查询结果类型。 */

export type SlsAccount = 'prod' | 'test'

export interface SlsProject {
  id: number
  name: string
  account: SlsAccount
  account_display: string
  endpoint: string
  description: string
}

export interface SlsLogstore {
  id: number
  project: number
  project_name: string
  name: string
  description: string
}

export interface SlsQueryTemplate {
  id: number
  logstore: number
  name: string
  query: string
  /** 相对当前时间的时间范围（秒） */
  time_range: number
  order: number
}

export interface SlsLogEntry {
  /** epoch 秒 */
  time: number
  contents: Record<string, string>
}

export interface SlsQueryPayload {
  logstore: number
  query: string
  from_time: number
  to_time: number
  limit: number
  topic?: string
  reverse: boolean
}

export interface SlsHistogramBucket {
  /** 桶起止时间（epoch 秒） */
  from: number
  to: number
  /** 桶内日志条数 */
  count: number
}

export interface SlsHistogram {
  buckets: SlsHistogramBucket[]
  total: number
  completed: boolean
}

export interface SlsQueryResult {
  logs: SlsLogEntry[]
  /** 命中的日志总数（可能大于本次返回条数） */
  total: number
  /** 是否已完整返回（false 表示被条数截断） */
  completed: boolean
  elapsed_ms: number
  /** 日志时间分布直方图（查询失败或未返回时为 null） */
  histogram?: SlsHistogram | null
  logstore: { id: number; name: string; project: string }
}
