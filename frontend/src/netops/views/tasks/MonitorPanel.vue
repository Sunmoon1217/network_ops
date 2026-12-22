<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { getCeleryStatus, getQueueBacklog, getQueueStatus, getRedisStatus } from '@/api/monitor'
import StatCard from '@/components/StatCard.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import type { BacklogMessageBrief, BacklogStatus, CeleryStatus, CeleryTaskInfo, QueueStatus, RedisStatus } from '@/types'

// ---------------------------------------------------------------------------
// 运行监控：Redis 服务状态（INFO）+ Celery worker/任务（inspect）+ 队列积压
// （manage.py queue / queue backlog），30s 轮询。全部只读——取消任务在「任务列表」、
// 背压是生产者自己的事，本页绝不干预。
// ---------------------------------------------------------------------------

const POLL_MS = 30_000
const redisStatus = ref<RedisStatus | null>(null)
const celeryStatus = ref<CeleryStatus | null>(null)
const queueStatus = ref<QueueStatus | null>(null)
const backlogStatus = ref<BacklogStatus | null>(null)
const redisError = ref('')
const celeryError = ref('')
const queueError = ref('')
let timer: ReturnType<typeof setInterval> | null = null
let polling = false

/**
 * 失败原因要能自证：只报「接口不可达」会把 401（未认证）/ 404（后端旧）/ 超时混成一种，
 * 排查时看不出到底是哪层出了问题。这里把 HTTP 状态与 DRF 的 detail 带出来。
 */
const describeError = (reason: unknown, label: string): string => {
  const err = reason as { response?: { status?: number; data?: { detail?: string } } } | undefined
  const status = err?.response?.status
  if (status === 401) return `${label}获取失败：401 未认证（token 失效或未带上，请重新登录）`
  if (status) {
    const detail = err?.response?.data?.detail
    return `${label}获取失败：HTTP ${status}${detail ? `（${detail}）` : ''}`
  }
  return `${label}获取失败：网络错误或超时（后端无响应）`
}

const fetchAll = async () => {
  if (polling) return
  polling = true
  const [redis, celery, queue, backlog] = await Promise.allSettled([
    getRedisStatus(), getCeleryStatus(), getQueueStatus(), getQueueBacklog(),
  ])
  if (redis.status === 'fulfilled') {
    redisStatus.value = redis.value.data
    redisError.value = ''
  } else {
    redisError.value = describeError(redis.reason, 'Redis 状态')
  }
  if (celery.status === 'fulfilled') {
    celeryStatus.value = celery.value.data
    celeryError.value = ''
  } else {
    celeryError.value = describeError(celery.reason, 'Celery 状态')
  }
  if (queue.status === 'fulfilled') {
    queueStatus.value = queue.value.data
    queueError.value = ''
  } else {
    queueError.value = describeError(queue.reason, '队列积压')
  }
  if (backlog.status === 'fulfilled') {
    backlogStatus.value = backlog.value.data
  }
  polling = false
}

onMounted(() => {
  fetchAll()
  timer = setInterval(fetchAll, POLL_MS)
})
onUnmounted(() => {
  if (timer) clearInterval(timer)
})

const checkedAt = computed(() => {
  const stamp = celeryStatus.value?.checked_at ?? redisStatus.value?.checked_at
  return stamp ? new Date(stamp * 1000).toLocaleTimeString() : '--'
})

const formatUptime = (seconds: number) => {
  if (seconds < 60) return `${seconds}s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`
  return `${Math.floor(seconds / 86400)}d`
}

// --------------------------------- Redis ----------------------------------
const FRAG_WARN = 1.5 // 碎片率警戒线：超过说明 RSS 远大于逻辑占用
const memRatio = computed(() => redisStatus.value?.memory.used_ratio ?? null)
const memDanger = computed(() => memRatio.value !== null && memRatio.value > 0.8)

/** 第一行：内存画像（用量 / 峰值 / 驻留 / 碎片） */
const redisMemoryCards = computed(() => {
  const s = redisStatus.value
  if (!s?.redis_ok) return []
  const ratio = s.memory.used_ratio
  const danger = memDanger.value ? 'var(--el-color-danger)' : undefined
  const fragWarn = s.memory.fragmentation > FRAG_WARN ? 'var(--el-color-warning)' : undefined
  return [
    { label: '内存使用', value: s.memory.used_human ?? '--', color: danger },
    { label: '内存使用率', value: ratio !== null ? `${(ratio * 100).toFixed(1)}%` : '不限制', color: danger },
    { label: '内存峰值', value: s.memory.peak_human ?? '--' },
    { label: '常驻内存(RSS)', value: s.memory.rss_human ?? '--' },
    { label: '碎片率', value: s.memory.fragmentation.toFixed(2), color: fragWarn },
  ]
})

/** 第二行：吞吐与键空间 */
const redisThroughputCards = computed(() => {
  const s = redisStatus.value
  if (!s?.redis_ok) return []
  return [
    { label: '连接客户端', value: s.clients.connected, color: s.clients.blocked ? 'var(--el-color-warning)' : undefined },
    { label: '阻塞客户端', value: s.clients.blocked, color: s.clients.blocked ? 'var(--el-color-warning)' : undefined },
    { label: '每秒命令', value: s.stats.ops_per_sec },
    { label: '命中率', value: s.stats.hit_rate !== null ? `${(s.stats.hit_rate * 100).toFixed(1)}%` : '--' },
    { label: '键总数', value: s.keyspace.total_keys },
    { label: '逐出键', value: s.stats.evicted_keys, color: s.stats.evicted_keys ? 'var(--el-color-warning)' : undefined },
    { label: '过期键', value: s.stats.expired_keys },
  ]
})

/** 背景信息（版本 / 模式 / 运行时长 / 累计命令）不值得占卡片位，收进一行 descriptions */
const redisDetails = computed(() => {
  const s = redisStatus.value
  if (!s?.redis_ok) return []
  return [
    ['版本', s.server.version ?? '--'],
    ['运行模式', s.server.mode ?? '--'],
    ['运行时长', formatUptime(s.server.uptime_seconds)],
    ['累计命令', String(s.stats.total_commands)],
  ]
})

// --------------------------------- Celery ---------------------------------
const activeRows = computed(() => celeryStatus.value?.active ?? [])
const completedRows = computed(() => celeryStatus.value?.completed ?? [])
const pendingRows = computed(() => {
  const s = celeryStatus.value
  if (!s) return []
  return [
    ...s.reserved.map((t) => ({ ...t, segment: '已取走待执行' })),
    ...s.scheduled.map((t) => ({ ...t, segment: '延迟(eta)' })),
  ]
})

/** worker 行带各自的执行中 / 待执行计数（按任务行上的 worker 名归组） */
const workerRows = computed(() =>
  (celeryStatus.value?.workers ?? []).map((w) => ({
    ...w,
    activeCount: activeRows.value.filter((t) => t.worker === w.name).length,
    pendingCount: pendingRows.value.filter((t) => t.worker === w.name).length,
  }))
)

/** 每个 worker 声明消费的队列（active_queues），展开面板展示 */
const workerQueues = computed(() => new Map(Object.entries(celeryStatus.value?.worker_queues ?? {})))

/** 各队列当前排队深度（与队列积压组同源，30s 轮询），供 worker 展开面板展示 */
const queueDepths = computed(() => new Map(Object.entries(queueStatus.value?.queues ?? {})))

/** 每个 worker 的待处理明细（执行中 + 已取走待执行 + 延迟），分组标题已示 worker 名 */
const perWorkerTasks = computed(() => {
  const rows: Array<CeleryTaskInfo & { segment: string }> = [
    ...activeRows.value.map((t) => ({ ...t, segment: '执行中' })),
    ...pendingRows.value,
  ]
  const map = new Map<string, Array<CeleryTaskInfo & { segment: string }>>()
  for (const w of workerRows.value) map.set(w.name, [])
  for (const t of rows) {
    const list = map.get(t.worker)
    if (list) list.push(t)
  }
  return map
})

// 最近完成的 Celery 任务收进抽屉：完整执行史有 100 条，不值得常驻主页面
const completedVisible = ref(false)

// 任务时间点带日期：排队可能跨越午夜，只看时分秒会误判
const formatStamp = (stamp?: number | null) =>
  (stamp ? new Date(stamp * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }) : '--')
const formatIso = (value?: string | null) => (value ? formatStamp(new Date(value).getTime() / 1000) : '--')
const formatSeconds = (seconds?: number | null) => {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '--'
  const total = Math.round(seconds)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const rest = total % 60
  if (hours) return `${hours}小时${minutes}分${rest}秒`
  if (minutes) return `${minutes}分${rest}秒`
  return `${rest}秒`
}
const formatSpan = (start?: number | null, end?: number | null) =>
  (start && end ? formatSeconds(end - start) : '--')
const formatIdle = (ms?: number) => (ms == null ? '--' : `${Math.round(ms / 1000)}s`)

const STATE_TAGS: Record<string, string> = {
  SUCCESS: 'success',
  FAILURE: 'danger',
  RETRY: 'warning',
  REVOKED: 'info',
}
const stateTag = (state?: string) => STATE_TAGS[state || ''] || 'info'

// --------------------------------- 队列积压 --------------------------------
const queueCards = computed(() => {
  const s = queueStatus.value
  if (!s?.redis_ok) return []
  const t = s.thresholds ?? {}
  const danger = 'var(--el-color-danger)'
  const mark = (v: number, limit?: number) => (limit !== undefined && v > limit ? danger : undefined)
  const lag = s.stream?.lag ?? s.stream?.xlen ?? 0
  // 消费者心跳：缺失（键不存在）是 consumer 未启动/死亡超 TTL；超阈值是消费循环卡住的信号
  const stale = t.heartbeat_stale
  const hb = s.heartbeat_age
  const hbColor = hb == null ? danger : stale !== undefined && hb > stale ? 'var(--el-color-warning)' : undefined
  const hbValue = hb == null ? '缺失' : hb > 90 ? `${Math.round(hb / 60)}分钟前` : `${Math.round(hb)}s 前`
  // 每个声明的队列一张卡（后端按 CELERY_TASK_ROUTES 动态收集：celery / access_flow / fast…）
  const queueCardsList = Object.entries(s.queues).map(([name, length]) => ({
    label: `${name} 队列`,
    value: length,
    color: mark(length, t.max_queue),
  }))
  return [
    ...queueCardsList,
    { label: '执行中未确认', value: s.unacked, color: mark(s.unacked, t.max_unacked) },
    { label: 'Stream 积压', value: lag, color: mark(lag, t.max_stream_lag) },
    { label: '待确认(PEL)', value: s.stream?.pending ?? 0, color: mark(s.stream?.pending ?? 0, t.max_pending) },
    { label: '消费者心跳', value: hbValue, color: hbColor },
  ]
})

const queueAlerts = computed(() => queueStatus.value?.alerts ?? [])

/** 队列头部消息抽屉：从 worker 展开面板的队列表进入（数据与队列积压组同源缓存） */
const queueMsgsDrawer = ref<{ queue: string; rows: BacklogMessageBrief[] } | null>(null)
const streamPendingRows = computed(() => backlogStatus.value?.stream?.pending ?? [])
const streamUndeliveredRows = computed(() => backlogStatus.value?.stream?.undelivered ?? [])
const poisonCount = computed(() => streamPendingRows.value.filter((e) => (e.deliveries ?? 0) >= 10).length)
</script>

<template>
  <div class="monitor-panel">
    <div class="panel-refresh">刷新于 {{ checkedAt }} · 30s 自动刷新</div>

    <!-- ───────────────────────── Redis ───────────────────────── -->
    <section class="monitor-section">
      <h3 class="group-title">Redis</h3>
      <el-alert v-if="redisError" :title="redisError" type="warning" :closable="false" show-icon />
      <el-alert
        v-else-if="redisStatus && !redisStatus.redis_ok"
        :title="`Redis 不可达：${redisStatus.error ?? ''}`"
        type="error"
        :closable="false"
        show-icon
      />
      <template v-else-if="redisStatus">
        <div class="stat-row">
          <StatCard v-for="c in redisMemoryCards" :key="c.label" :label="c.label" :value="c.value" :color="c.color" style="flex: 1; min-width: 130px;" />
        </div>
        <div class="stat-row">
          <StatCard v-for="c in redisThroughputCards" :key="c.label" :label="c.label" :value="c.value" :color="c.color" style="flex: 1; min-width: 130px;" />
        </div>
        <el-descriptions :column="4" border size="small">
          <el-descriptions-item v-for="[label, value] in redisDetails" :key="label" :label="label">{{ value }}</el-descriptions-item>
        </el-descriptions>
      </template>
    </section>

    <!-- ───────────────────────── Celery ───────────────────────── -->
    <section class="monitor-section">
      <h3 class="group-title">Celery</h3>
      <el-alert v-if="celeryError" :title="celeryError" type="warning" :closable="false" show-icon />
      <el-alert
        v-else-if="celeryStatus && !celeryStatus.ok"
        :title="celeryStatus.error ?? 'worker 无应答'"
        type="error"
        :closable="false"
        show-icon
      />
      <template v-else-if="celeryStatus">
        <DataTable height="auto" :table-key="TABLE_KEYS.monitorWorkers" :data="workerRows">
          <DataColumn type="expand" width="48">
            <template #default="{ row }">
              <div class="worker-expand">
                <template v-if="workerQueues.get(row.name)?.length">
                  <h5 class="expand-title">消费的队列</h5>
                  <DataTable height="auto" :data="workerQueues.get(row.name) ?? []" :compact="true">
                    <DataColumn prop="name" label="队列" :min-width="140" />
                    <DataColumn prop="exchange" label="exchange" :min-width="140">
                      <template #default="{ row: q }">{{ q.exchange || '(默认)' }}</template>
                    </DataColumn>
                    <DataColumn prop="routing_key" label="routing_key" :min-width="140">
                      <template #default="{ row: q }">{{ q.routing_key || '(空)' }}</template>
                    </DataColumn>
                    <DataColumn prop="depth" label="排队中" :width="100" align="right">
                      <template #default="{ row: q }">{{ queueDepths.get(q.name) ?? '--' }}</template>
                    </DataColumn>
                    <DataColumn label="头部消息" :width="100">
                      <template #default="{ row: q }">
                        <el-link
                          type="primary"
                          :underline="false"
                          :disabled="!(backlogStatus?.queues?.[q.name]?.length)"
                          @click="queueMsgsDrawer = { queue: q.name, rows: backlogStatus?.queues?.[q.name] ?? [] }"
                        >
                          查看{{ backlogStatus?.queues?.[q.name]?.length ? ` (${backlogStatus.queues[q.name].length})` : '' }}
                        </el-link>
                      </template>
                    </DataColumn>
                  </DataTable>
                </template>
                <p v-else class="empty-hint">未声明消费队列</p>

                <template v-if="perWorkerTasks.get(row.name)?.length">
                  <h5 class="expand-title">任务明细</h5>
                  <DataTable height="auto" :data="perWorkerTasks.get(row.name) ?? []">
                    <DataColumn prop="name" label="任务" :min-width="220" />
                    <DataColumn prop="submitted" label="提交时间" :width="150">
                      <template #default="{ row: task }">{{ formatStamp(task.submitted) }}</template>
                    </DataColumn>
                    <DataColumn prop="started" label="领取时间" :width="150">
                      <template #default="{ row: task }">{{ formatStamp(task.started) }}</template>
                    </DataColumn>
                    <DataColumn prop="eta" label="计划执行" :width="150">
                      <template #default="{ row: task }">{{ task.eta ? formatIso(task.eta) : '待领取' }}</template>
                    </DataColumn>
                    <DataColumn prop="runtime" label="已跑" :width="100">
                      <template #default="{ row: task }">{{ task.runtime != null ? `${task.runtime}s` : '--' }}</template>
                    </DataColumn>
                    <DataColumn prop="args" label="参数" :min-width="200" />
                  </DataTable>
                </template>
              </div>
            </template>
          </DataColumn>
          <DataColumn prop="name" label="Worker" :min-width="220" />
          <DataColumn prop="status" label="状态" :width="90" anchor>
            <template #default="{ row }">
              <el-tag type="success" size="small">{{ row.status }}</el-tag>
            </template>
          </DataColumn>
          <DataColumn prop="concurrency" label="并发" :width="90" />
          <DataColumn prop="activeCount" label="执行中" :width="90" />
          <DataColumn prop="pendingCount" label="待执行" :width="90" />
          <DataColumn prop="processed" label="累计处理" :min-width="110" />
        </DataTable>

        <div class="section-head">
          <h4 class="section-title">最近完成的 Celery 任务</h4>
          <el-button size="small" link type="primary" @click="completedVisible = true">
            查看记录（{{ completedRows.length }}）
          </el-button>
        </div>
        <p class="section-hint">worker 实际执行史（Celery 信号埋点），与「任务列表」里的业务任务不是一回事。</p>
      </template>
    </section>

    <!-- ─────────────────────── 队列积压 ─────────────────────── -->
    <section class="monitor-section">
      <h3 class="group-title">队列积压</h3>
      <el-alert v-if="queueError" :title="queueError" type="warning" :closable="false" show-icon />
      <el-alert
        v-else-if="queueStatus && !queueStatus.redis_ok"
        :title="`Redis 不可达，队列状态未知：${queueStatus.error ?? ''}`"
        type="error"
        :closable="false"
        show-icon
      />
      <template v-else-if="queueStatus">
        <div class="stat-row">
          <StatCard v-for="c in queueCards" :key="c.label" :label="c.label" :value="c.value" :color="c.color" style="flex: 1; min-width: 140px;" />
        </div>
        <div v-if="queueAlerts.length" class="alert-list">
          <el-alert
            v-for="(a, i) in queueAlerts"
            :key="i"
            :title="a.message"
            :type="a.level === 'critical' ? 'error' : 'warning'"
            :closable="false"
            show-icon
          />
        </div>

        <h4 class="section-title">Stream 待确认（PEL，已投递未确认）</h4>
        <p v-if="poisonCount" class="section-hint">其中 {{ poisonCount }} 条重投已达 10 次，疑似毒消息，处理前先查 consumer 日志。</p>
        <DataTable height="auto" :table-key="TABLE_KEYS.monitorStreamPending" :data="streamPendingRows">
          <DataColumn prop="id" label="消息 ID" :min-width="220" show-overflow-tooltip />
          <DataColumn prop="hostname" label="设备" :min-width="150">
            <template #default="{ row }">{{ row.hostname ?? row.device_id ?? '--' }}</template>
          </DataColumn>
          <DataColumn prop="idle_ms" label="空闲" :width="110" anchor>
            <template #default="{ row }">{{ formatIdle(row.idle_ms) }}</template>
          </DataColumn>
          <DataColumn prop="deliveries" label="重投次数" :width="110">
            <template #default="{ row }">{{ row.deliveries ?? 0 }}</template>
          </DataColumn>
        </DataTable>

        <h4 class="section-title">Stream 未投递积压</h4>
        <DataTable height="auto" :table-key="TABLE_KEYS.monitorStreamUndelivered" :data="streamUndeliveredRows">
          <DataColumn prop="id" label="消息 ID" :min-width="220" show-overflow-tooltip />
          <DataColumn prop="hostname" label="设备" :min-width="150">
            <template #default="{ row }">{{ row.hostname ?? row.device_id ?? '--' }}</template>
          </DataColumn>
        </DataTable>
      </template>
    </section>

    <!-- 最近完成的 Celery 任务：完整执行史收进抽屉 -->
    <el-drawer v-model="completedVisible" title="最近完成的 Celery 任务" size="65%">
      <div class="completed-drawer">
        <p class="section-hint">来自 Celery 信号埋点（提交 / 领取 / 完成时刻），是 worker 实际执行记录，与「任务列表」里的业务任务不是一回事。</p>
        <div class="completed-table">
          <DataTable height="100%" :table-key="TABLE_KEYS.monitorCompleted" :data="completedRows">
            <DataColumn prop="name" label="任务" :min-width="220" />
            <DataColumn prop="worker" label="Worker" :min-width="160" />
            <DataColumn prop="submitted" label="提交时间" :width="150" anchor>
              <template #default="{ row }">{{ formatStamp(row.submitted) }}</template>
            </DataColumn>
            <DataColumn prop="started" label="领取时间" :width="150" anchor>
              <template #default="{ row }">{{ formatStamp(row.started) }}</template>
            </DataColumn>
            <DataColumn prop="finished" label="完成时间" :width="150" anchor>
              <template #default="{ row }">{{ formatStamp(row.finished) }}</template>
            </DataColumn>
            <DataColumn prop="state" label="状态" :width="100" anchor>
              <template #default="{ row }">
                <el-tag :type="stateTag(row.state) as any" size="small">{{ row.state || '--' }}</el-tag>
              </template>
            </DataColumn>
            <DataColumn prop="duration" label="耗时" :width="120">
              <template #default="{ row }">{{ formatSpan(row.started, row.finished) }}</template>
            </DataColumn>
          </DataTable>
        </div>
      </div>
    </el-drawer>

    <!-- 队列头部消息抽屉：从 worker 展开面板的「消费的队列」进入 -->
    <el-drawer :model-value="!!queueMsgsDrawer" title="队列头部消息" size="60%" @close="queueMsgsDrawer = null">
      <div v-if="queueMsgsDrawer" class="completed-drawer">
        <p class="section-hint">
          队列 <b>{{ queueMsgsDrawer.queue }}</b> 头部最先被领取的 {{ queueMsgsDrawer.rows.length }} 条消息（每队列最多展示 20 条），这些消息尚未被任何 worker 领取。
        </p>
        <div class="completed-table">
          <DataTable height="100%" :data="queueMsgsDrawer.rows">
            <DataColumn prop="task" label="任务" :min-width="240">
              <template #default="{ row }">{{ row.task ?? '--' }}</template>
            </DataColumn>
            <DataColumn prop="id" label="消息 ID" :min-width="220" show-overflow-tooltip />
            <DataColumn prop="args" label="参数预览" :min-width="260" show-overflow-tooltip />
            <DataColumn prop="decode_error" label="解析" :width="90" anchor>
              <template #default="{ row }">
                <el-tag v-if="row.decode_error" type="warning" size="small">异常</el-tag>
                <span v-else>--</span>
              </template>
            </DataColumn>
          </DataTable>
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.monitor-panel { display: flex; flex-direction: column; gap: 12px; }
.panel-refresh { align-self: flex-end; font-size: 12px; color: var(--el-text-color-secondary); }
.group-title { margin: 6px 0 2px; font-size: 16px; font-weight: 600; color: var(--el-text-color-primary); }
.stat-row { display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 8px; }
.section-title { margin: 14px 0 8px; font-size: 14px; color: var(--el-text-color-primary); }
.section-head { display: flex; align-items: baseline; gap: 10px; }
.section-head .section-title { flex: none; }
.section-hint { margin: 0 0 8px; font-size: 12px; color: var(--el-text-color-secondary); }
/* 展开面板缩进与类型列宽（48px）对齐，列宽基准见 DataColumn.vue 的 isTypeCol 注释 */
.worker-expand { display: flex; flex-direction: column; gap: 8px; padding: 4px 12px 8px 48px; }
.expand-title { margin: 4px 0 0; font-size: 13px; font-weight: 600; color: var(--el-text-color-primary); }
.empty-hint { margin: 0; font-size: 12px; color: var(--el-text-color-secondary); }
.alert-list { display: flex; flex-direction: column; gap: 8px; margin: 8px 0; }
.completed-drawer { display: flex; flex-direction: column; gap: 8px; height: 100%; }
.completed-table { flex: 1; min-height: 0; }
</style>
