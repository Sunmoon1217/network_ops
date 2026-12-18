import api from './index'

import type {
  TaskStage, Task, TaskFailureSummary, Paginated, DeviceOption,
} from '@/types'

// 列表 / 详情
export const getTasks = (params?: Record<string, any>) =>
  api.get<Paginated<Task>>('/api/core/tasks/', { params })

// 失败任务按「类型 + 目标 + 错误」聚合（周期任务排障：只看首末时间与持续时长）
export const getTaskFailureSummary = (params?: Record<string, any>) =>
  api.get<TaskFailureSummary[]>('/api/core/tasks/failure_summary/', { params })

export const getTask = (id: number) =>
  api.get<Task>(`/api/core/tasks/${id}/`)

// 创建任务（创建后后端立即投递异步任务）
export const createTask = (data: { device: number; task_type: string; params?: Record<string, any> }) =>
  api.post<Task>('/api/core/tasks/', data)

// 取消任务
export const cancelTask = (id: number) =>
  api.post<Task>(`/api/core/tasks/${id}/cancel/`)

// 设备下拉：契约要求一次取 500 条
export const getTaskDeviceOptions = () =>
  api.get<Paginated<DeviceOption>>('/api/assets/devices/', { params: { page_size: 500 } })
