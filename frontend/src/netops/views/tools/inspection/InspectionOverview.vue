<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import { useGrafanaPanelUrl } from '@/composables/useGrafanaPanelUrl'
import { getInspectionConfig, getInspectionRuns, getInspectionSummary } from '@/api/inspection'

import type { InspectionConfig, InspectionRun, InspectionSummary } from '@/types'

const router = useRouter()
const config = ref<InspectionConfig | null>(null)

const today = (() => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
})()

const run = ref<InspectionRun | null>(null)
const runLoading = ref(false)
const summary = ref<InspectionSummary | null>(null)
const summaryLoading = ref(false)

const pad = (v: number) => String(v).padStart(2, '0')
const scheduleHint = computed(() => {
  if (!config.value) return '加载中…'
  const t = `${pad(config.value.schedule_hour)}:${pad(config.value.schedule_minute)}`
  return `每日 ${t} · 采集 ${config.value.window_start.slice(0, 5)}–${config.value.window_end.slice(0, 5)}`
})

const fmtPct = (v: number | null) => (v == null ? '—' : `${v}%`)
const fmtTime = (v: string | null) => (v ? v.replace('T', ' ').slice(0, 19) : '—')
const maxTagType = (value: number | null) => {
  if (value == null) return 'info'
  if (value >= 80) return 'danger'
  if (value >= 60) return 'warning'
  return 'success'
}

const runStatus = computed(() => {
  if (!run.value) return { tag: 'info' as const, text: '未执行' }
  return { tag: run.value.status === 'success' ? ('success' as const) : ('danger' as const), text: run.value.status === 'success' ? '成功' : '失败' }
})

const cpuUrl = useGrafanaPanelUrl('panel-1')
const gaugeUrl = useGrafanaPanelUrl('panel-2')

const loadAll = async () => {
  runLoading.value = true
  try {
    run.value = (await getInspectionRuns({ date: today, page_size: 1 })).data.results[0] ?? null
  } catch {
    run.value = null
  } finally {
    runLoading.value = false
  }
  summaryLoading.value = true
  try {
    summary.value = (await getInspectionSummary({ date: today })).data
  } catch {
    summary.value = null
  } finally {
    summaryLoading.value = false
  }
  try {
    config.value = (await getInspectionConfig()).data
  } catch {
    config.value = null
  }
}

onMounted(loadAll)

const goDetail = () => router.push('/monitor/inspection/device')
const goConfig = () => router.push('/monitor/inspection/config')
</script>

<template>
  <PageLayout title="巡检总览">
    <div class="overview">
      <div class="overview-head">
        <div class="head-left">
          <span class="head-date">今天 {{ today }}</span>
          <span class="head-sched">{{ scheduleHint }}</span>
        </div>
        <div class="head-right">
          <el-button @click="goDetail">查看详情</el-button>
          <el-button type="primary" @click="goConfig">巡检配置</el-button>
        </div>
      </div>

      <div class="card-grid">
        <!-- 今日批次 -->
        <div class="inspect-card" @click="goDetail">
          <div class="card-head">
            <div class="card-title">
              <span>今日巡检批次</span>
            </div>
            <el-tag v-if="!runLoading" :type="runStatus.tag" effect="light">{{ runStatus.text }}</el-tag>
            <el-tag v-else type="info" effect="light">加载中…</el-tag>
          </div>

          <div class="card-metrics">
            <div class="metric">
              <span class="metric-label">目标数</span>
              <span class="metric-value">{{ run?.target_count ?? 0 }}</span>
            </div>
            <div class="metric">
              <span class="metric-label">样本条数</span>
              <span class="metric-value">{{ run?.sample_count ?? 0 }}</span>
            </div>
            <div class="metric">
              <span class="metric-label">完成时间</span>
              <span class="metric-value small">{{ fmtTime(run?.finished_at ?? null) }}</span>
            </div>
          </div>

          <div v-if="run?.error" class="card-foot danger">{{ run.error }}</div>
          <div v-else-if="run" class="card-foot muted">巡检已落库，点击查看详情</div>
          <div v-else class="card-foot muted">今日尚无巡检结果</div>

          <div class="card-action">查看详情 →</div>
        </div>

        <!-- 今日概览 -->
        <div class="inspect-card" @click="goDetail">
          <div class="card-head">
            <div class="card-title">
              <span>今日概览</span>
            </div>
            <el-tag v-if="!summaryLoading && summary?.date" type="success" effect="light">{{ summary.date }}</el-tag>
            <el-tag v-else-if="summaryLoading" type="info" effect="light">加载中…</el-tag>
          </div>

          <div class="card-metrics">
            <div class="metric">
              <span class="metric-label">统计目标数</span>
              <span class="metric-value">{{ summary?.target_count ?? 0 }}</span>
            </div>
            <div class="metric">
              <span class="metric-label">整体日均</span>
              <span class="metric-value">{{ fmtPct(summary?.avg ?? null) }}</span>
            </div>
            <div class="metric">
              <span class="metric-label">峰值 TOP5</span>
              <span class="metric-value small top-tags">
                <el-tag v-for="row in summary?.top ?? []" :key="row.name" size="small" :type="maxTagType(row.max)" class="top-tag">
                  {{ row.name }} {{ fmtPct(row.max) }}
                </el-tag>
                <span v-if="!summary?.top?.length">—</span>
              </span>
            </div>
          </div>

          <div class="card-foot muted">按统一巡检目标逐行统计日均 / 峰值 / 最低</div>

          <div class="card-action">查看详情 →</div>
        </div>
      </div>

      <div class="config-hint">
        <el-alert
          type="info"
          :closable="false"
          show-icon
          :title="scheduleHint"
          description="时间点 / 采集时段 / 巡检目标（主题 + 主机参数 + 监控项参数）均可在「巡检配置」里调整，保存后下次 tick 自动生效。"
        />
      </div>
      <div class="panel-grid">
        <div class="panel-card">
          <div class="panel-title">CPU 使用率趋势</div>
          <iframe :src="cpuUrl" title="CPU 使用率趋势" class="panel-frame" loading="lazy" />
        </div>
        <div class="panel-card">
          <div class="panel-title">资源仪表盘</div>
          <iframe :src="gaugeUrl" title="资源仪表盘" class="panel-frame" loading="lazy" />
        </div>
      </div>
    </div>
  </PageLayout>
</template>

<style scoped>
.overview { display: flex; flex-direction: column; gap: 14px; }
.overview-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
.head-left { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.head-date { font-size: 15px; font-weight: 600; }
.head-sched { font-size: 12px; color: var(--el-text-color-secondary); }

.card-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }

.inspect-card {
  position: relative;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 12px;
  padding: 18px 20px 16px;
  cursor: pointer;
  transition: box-shadow 0.18s, transform 0.18s, border-color 0.18s;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.inspect-card:hover {
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.08);
  border-color: var(--el-color-primary-light-5);
  transform: translateY(-1px);
}
.card-head { display: flex; align-items: center; justify-content: space-between; }
.card-title { display: flex; align-items: center; gap: 8px; font-size: 15px; font-weight: 600; }

.card-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.metric { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.metric-label { font-size: 12px; color: var(--el-text-color-secondary); }
.metric-value { font-size: 20px; font-weight: 700; color: var(--el-text-color-primary); }
.metric-value.small { font-size: 13px; font-weight: 500; font-variant-numeric: tabular-nums; }
.top-tags { display: flex; flex-wrap: wrap; gap: 4px; }
.top-tag { max-width: 100%; }

.card-foot { font-size: 12px; color: var(--el-text-color-primary); }
.card-foot.muted { color: var(--el-text-color-secondary); }
.card-foot.danger { color: var(--el-color-danger); }

.card-action {
  position: absolute;
  right: 18px;
  bottom: 12px;
  font-size: 12px;
  color: var(--el-color-primary);
  opacity: 0;
  transition: opacity 0.18s;
}
.inspect-card:hover .card-action { opacity: 1; }

.config-hint { margin-top: 4px; }

.panel-grid { display: grid; grid-template-columns: 2fr 1fr; gap: 14px; }
.panel-card {
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 12px;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.panel-title { font-size: 15px; font-weight: 600; }
.panel-frame { width: 100%; height: 300px; border: 0; }

@media (max-width: 960px) {
  .card-grid { grid-template-columns: 1fr; }
  .panel-grid { grid-template-columns: 1fr; }
}
</style>
