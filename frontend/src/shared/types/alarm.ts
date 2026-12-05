/** 告警记录列表行（/api/analysis/alarms/）：不随行带原始报文 payload */
export interface Alarm {
    id: number
    /** 来源：sls（SLS 告警）/ cloudmonitor（云监控告警） */
    source: string
    source_display: string
    subject: string
    /** 级别按推送原文记录，各来源取值不同（后端不做归一）；空串 = 未分级 */
    severity: string
    /** 告警对象标识（IP / 实例 ID 等）；空串 = 未提取到 */
    target: string
    occurred_at: string | null
    received_at: string
}

/** 告警详情（/api/analysis/alarms/<id>/）：列表行 + 原始报文 */
export interface AlarmDetail extends Alarm {
    payload: Record<string, unknown>
}

/** 按来源 / 级别的计数项 */
export interface AlarmCount {
    value: string
    label: string
    count: number
}

/** 告警全局统计（/api/analysis/alarms/summary/，不随列表过滤变化） */
export interface AlarmSummary {
    total: number
    /** 今日（服务器时区）接收数 */
    today: number
    /** 全部来源都列出，没数据的计 0 */
    by_source: AlarmCount[]
    /** 只列出现过的级别，按数量降序 */
    by_severity: AlarmCount[]
}
