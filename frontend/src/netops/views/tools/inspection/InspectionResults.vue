<script setup lang="ts">
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useCrudApi } from '@/composables/useCrudApi'
import { getInspectionMetrics, getInspectionRuns, getInspectionSamples, getInspectionSummary } from '@/api/inspection'

import type { InspectionMetric, InspectionRun, InspectionSample, InspectionSummary } from '@/types'

const props = defineProps<{
  date: string
  /** 是否展示顶部统计卡片（详情页隐藏，抽屉里显示） */
  showStats?: boolean
}>()

const run = ref<InspectionRun | null>(null)
const runLoading = ref(false)
const summary = ref<InspectionSummary | null>(null)
const summaryLoading = ref(false)
/** 视图模式：日统计 / 历史明细 */
const mode = ref<'metrics' | 'samples'>('metrics')

const {
  data: metrics,
  loading: metricsLoading,
  page: metricPage,
  pageSize: metricPageSize,
  total: metricTotal,
  fetchData: fetchMetrics,
  refetch: refetchMetrics,
  pageParams: metricParams,
} = useCrudApi<InspectionMetric>()

const {
  data: samples,
  loading: samplesLoading,
  page: samplePage,
  pageSize: samplePageSize,
  total: sampleTotal,
  fetchData: fetchSamples,
  refetch: refetchSamples,
  pageParams: sampleParams,
} = useCrudApi<InspectionSample>()

const loading = computed(() => runLoading.value || summaryLoading.value || metricsLoading.value || samplesLoading.value)

const loadRun = async () => {
  runLoading.value = true
  try {
    run.value = (await getInspectionRuns({ date: props.date, page_size: 1 })).data.results[0] ?? null
  } catch {
    run.value = null
  } finally {
    runLoading.value = false
  }
}

const load = async () => {
  await loadRun()
  summaryLoading.value = true
  try {
    summary.value = (await getInspectionSummary({ date: props.date })).data
  } catch {
    summary.value = null
  } finally {
    summaryLoading.value = false
  }
  metricPage.value = 1
  samplePage.value = 1
  await refetch()
}

const refetch = async () => {
  if (mode.value === 'metrics') {
    await fetchMetrics(() => getInspectionMetrics(metricParams({ date: props.date })))
  } else {
    await fetchSamples(() => getInspectionSamples(sampleParams({ date: props.date })))
  }
}

const switchMode = async (value: string | number | boolean | undefined) => {
  mode.value = value === 'samples' ? 'samples' : 'metrics'
  await refetch()
}

watch(() => props.date, load)
onMounted(load)

const fmtValue = (value: number | null) => (value == null ? '—' : String(value))
const fmtTime = (value: string | null) => (value ? value.replace('T', ' ').slice(0, 19) : '—')
const fmtClock = (clock: number) => {
  const d = new Date(clock * 1000)
  const pad = (v: number) => String(v).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}
const maxTagType = (value: number | null) => {
  if (value == null) return 'info'
  if (value >= 80) return 'danger'
  if (value >= 60) return 'warning'
  return 'success'
}

const statusTag = computed((): { type: 'success' | 'danger' | 'info'; text: string } => {
  if (run.value) {
    return { type: run.value.status === 'success' ? 'success' : 'danger', text: run.value.status === 'success' ? '成功' : '失败' }
  }
  return { type: 'info', text: '未执行' }
})

const statItems = computed((): { label: string; value: string; tagType?: 'success' | 'danger' | 'info' }[] => [
  { label: '巡检状态', value: statusTag.value.text, tagType: statusTag.value.type },
  { label: '目标数', value: String(summary.value?.target_count ?? 0) },
  { label: '整体日均', value: fmtValue(summary.value?.avg ?? null) },
  { label: '样本条数', value: String(run.value?.sample_count ?? 0) },
])
</script>

<template>
  <div class="results">
    <el-alert
      v-if="!run && !runLoading"
      type="info"
      :closable="false"
      show-icon
      title="该日期暂无巡检批次"
      description="可能尚未到巡检时间；可在「巡检配置」中调整巡检时间点与时间范围。"
      class="run-alert"
    />
    <el-alert
      v-else-if="run?.status === 'failed'"
      type="error"
      :closable="false"
      show-icon
      :title="`巡检失败：${run.error || '未知错误'}`"
      class="run-alert"
    />

    <div v-if="showStats !== false" class="stat-row">
      <div v-for="item in statItems" :key="item.label" class="stat-card">
        <div class="stat-label">{{ item.label }}</div>
        <div class="stat-value">
          <el-tag v-if="item.tagType" :type="item.tagType" size="default">{{ item.value }}</el-tag>
          <span v-else>{{ item.value }}</span>
        </div>
      </div>
    </div>

    <div v-if="showStats !== false && summary?.top.length" class="top-line">
      <span class="top-label">峰值 TOP5：</span>
      <el-tag v-for="row in summary.top" :key="row.name" size="small" :type="maxTagType(row.max)">
        {{ row.name }} {{ fmtValue(row.max) }}
      </el-tag>
    </div>

    <div class="mode-line">
      <el-radio-group :model-value="mode" size="small" @update:model-value="switchMode">
        <el-radio-button value="metrics">日统计</el-radio-button>
        <el-radio-button value="samples">历史明细</el-radio-button>
      </el-radio-group>
    </div>

    <div class="table-wrap">
      <DataTable
        v-if="mode === 'metrics'"
        :table-key="TABLE_KEYS.inspectionMetrics"
        :data="metrics"
        :loading="loading"
        height="100%"
        size="small"
      >
        <DataColumn prop="topic" label="巡检主题" min-width="130" show-overflow-tooltip />
        <DataColumn prop="host" label="主机" min-width="160" show-overflow-tooltip />
        <DataColumn prop="item_param" label="监控项参数" min-width="140" show-overflow-tooltip />
        <DataColumn prop="avg" label="日均" width="100">
          <template #default="{ row }">{{ fmtValue(row.avg) }}</template>
        </DataColumn>
        <DataColumn prop="max" label="峰值" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="maxTagType(row.max)">{{ fmtValue(row.max) }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="min" label="最低" width="100">
          <template #default="{ row }">{{ fmtValue(row.min) }}</template>
        </DataColumn>
        <DataColumn prop="samples" label="样本数" width="90" />
        <DataColumn prop="date" label="业务日期" width="120" />
      </DataTable>

      <DataTable
        v-else
        :table-key="TABLE_KEYS.inspectionSamples"
        :data="samples"
        :loading="loading"
        height="100%"
        size="small"
      >
        <DataColumn prop="topic" label="巡检主题" min-width="130" show-overflow-tooltip />
        <DataColumn prop="host_param" label="主机" min-width="160" show-overflow-tooltip />
        <DataColumn prop="itemid" label="监控项 ID" width="120" />
        <DataColumn prop="value" label="样本值" width="110">
          <template #default="{ row }">{{ fmtValue(row.value) }}</template>
        </DataColumn>
        <DataColumn prop="clock" label="采样时刻" width="170">
          <template #default="{ row }">{{ fmtClock(row.clock) }}</template>
        </DataColumn>
        <DataColumn prop="date" label="业务日期" width="120" />
      </DataTable>
    </div>

    <div class="pagination-wrap">
      <DataPagination
        v-if="mode === 'metrics'"
        v-model:page="metricPage"
        v-model:page-size="metricPageSize"
        :total="metricTotal"
        @change="refetchMetrics"
      />
      <DataPagination
        v-else
        v-model:page="samplePage"
        v-model:page-size="samplePageSize"
        :total="sampleTotal"
        @change="refetchSamples"
      />
    </div>
  </div>
</template>

<style scoped>
.results { display: flex; flex-direction: column; min-height: 0; gap: 10px; flex: 1; }
.run-alert { margin-top: 2px; }

.stat-row { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; flex-shrink: 0; }
.stat-card { background: var(--el-bg-color); border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 12px 14px; min-width: 0; }
.stat-label { font-size: 12px; color: var(--el-text-color-secondary); margin-bottom: 4px; }
.stat-value { font-size: 18px; font-weight: 600; color: var(--el-text-color-primary); display: flex; align-items: center; }

.top-line { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 12px; flex-shrink: 0; }
.top-label { color: var(--el-text-color-secondary); }

.mode-line { flex-shrink: 0; }

.table-wrap { flex: 1; min-height: 0; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.pagination-wrap { flex-shrink: 0; }

@media (max-width: 900px) {
  .stat-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
