import api from './index'

import type {
  InspectionConfig,
  InspectionConfigPayload,
  InspectionMetric,
  InspectionRun,
  InspectionSample,
  InspectionSummary,
  InspectionTarget,
  InspectionTargetPayload,
  Paginated,
} from '@/types'

// 巡检全局配置（单例）：时间点与每天采集时段
export const getInspectionConfig = () => api.get<InspectionConfig>('/api/analysis/inspection-config/')

export const updateInspectionConfig = (payload: Partial<InspectionConfigPayload>) =>
  api.patch<InspectionConfig>('/api/analysis/inspection-config/', payload)

// 统一巡检目标：读对所有登录用户开放，写限 operator 或超管
export const getInspectionTargets = (params?: Record<string, any>) =>
  api.get<Paginated<InspectionTarget>>('/api/analysis/inspection-targets/', { params })

export const createInspectionTarget = (payload: InspectionTargetPayload) =>
  api.post<InspectionTarget>('/api/analysis/inspection-targets/', payload)

export const updateInspectionTarget = (id: number, payload: Partial<InspectionTargetPayload>) =>
  api.patch<InspectionTarget>(`/api/analysis/inspection-targets/${id}/`, payload)

export const deleteInspectionTarget = (id: number) => api.delete(`/api/analysis/inspection-targets/${id}/`)

// 巡检日统计（只读）：date 缺省取最新有数据的一天，topic / host 模糊匹配
export const getInspectionMetrics = (params?: Record<string, any>) =>
  api.get<Paginated<InspectionMetric>>('/api/analysis/inspection-metrics/', { params })

// 日统计概览：目标数、整体日均与峰值 TOP5
export const getInspectionSummary = (params?: Record<string, any>) =>
  api.get<InspectionSummary>('/api/analysis/inspection-metrics/summary/', { params })

// 巡检历史明细（只读）：原始样本
export const getInspectionSamples = (params?: Record<string, any>) =>
  api.get<Paginated<InspectionSample>>('/api/analysis/inspection-samples/', { params })

// 巡检批次（只读）：每日一条，用于展示最新采集结果与失败原因
export const getInspectionRuns = (params?: Record<string, any>) =>
  api.get<Paginated<InspectionRun>>('/api/analysis/inspection-runs/', { params })
