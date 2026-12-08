import api from './index'

import type { Paginated, ScheduleTask } from '@/types'

// 周期任务目录：只读台账 + 开关（开关写 PeriodicTask.enabled，下一轮 beat 生效）
export const getScheduleTasks = (params?: Record<string, any>) =>
  api.get<Paginated<ScheduleTask>>('/api/core/schedule-tasks/', { params })

export const toggleScheduleTask = (id: number) =>
  api.post<ScheduleTask>(`/api/core/schedule-tasks/${id}/toggle/`)
