/** 周期任务目录（/api/core/schedule-tasks/，开关写 django_celery_beat 的 PeriodicTask.enabled） */

export interface ScheduleTask {
  id: number
  /** 条目标识：beat 型为调度条目名，chain 型为 Celery 任务全名 */
  name: string
  display_name: string
  description: string
  group: string
  group_display: string
  kind: 'beat' | 'chain'
  kind_display: string
  /** Celery 任务名 */
  task: string
  /** 调度摘要（每 N 秒 / cron 表达式）；链内任务为空串 */
  schedule_display: string
  /** 开关：beat 型为布尔；链内任务 null（没有调度开关） */
  enabled: boolean | null
  /** 上次调度时间（beat 没跑过 / 链内任务为 null） */
  last_run_at: string | null
  /** 累计执行次数（链内任务 null） */
  total_run_count: number | null
  updated_at: string
}
