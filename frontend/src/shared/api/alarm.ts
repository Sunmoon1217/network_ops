import api from './index'

import type { Alarm, AlarmDetail, AlarmSummary, Paginated } from '@/types'

// 告警列表（只读）：source / severity 精确过滤，start / end 为接收时间闭区间（ISO 8601）；不随行带 payload
export const getAlarms = (params?: Record<string, any>) =>
  api.get<Paginated<Alarm>>('/api/analysis/alarms/', { params })

// 告警详情：列表字段 + 原始报文 payload
export const getAlarm = (id: number) => api.get<AlarmDetail>(`/api/analysis/alarms/${id}/`)

// 告警全局统计（不随列表过滤变化）：总数 / 今日新增 / 按来源与级别计数
export const getAlarmSummary = () => api.get<AlarmSummary>('/api/analysis/alarms/summary/')
