import api from './index'
import type { SlsQueryPayload } from '@/types'

/** 按登记的 Logstore 查询日志；时间为 epoch 秒 */
export const querySlsLogs = (payload: SlsQueryPayload) =>
  api.post('/api/core/sls/query/', payload, { timeout: 60000 })
