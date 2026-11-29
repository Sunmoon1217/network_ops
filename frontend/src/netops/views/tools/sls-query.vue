<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { fetchAllPages } from '@/utils/fetchAllPages'
import { querySlsLogs } from '@/api/sls'
import type { SlsLogEntry, SlsLogstore, SlsQueryResult, SlsQueryTemplate } from '@/types'

/** 以当前时间为终点，向前取 minutes 分钟 */
const shortRange = (minutes: number): [Date, Date] => {
  const to = new Date()
  return [new Date(to.getTime() - minutes * 60 * 1000), to]
}

const logstores = ref<SlsLogstore[]>([])
const templates = ref<SlsQueryTemplate[]>([])
const selectedLogstore = ref<number | null>(null)
const selectedTemplate = ref<number | null>(null)
const query = ref('*')
const timeRange = ref<[Date, Date] | null>(shortRange(60))
const limit = ref(100)
const reverse = ref(true)

const optionsLoading = ref(false)
const loading = ref(false)
const optionsError = ref('')
const error = ref('')
const result = ref<SlsQueryResult | null>(null)

const logstoreGroups = computed(() => {
  const groups = new Map<string, SlsLogstore[]>()
  logstores.value.forEach((item) => {
    const list = groups.get(item.project_name) || []
    list.push(item)
    groups.set(item.project_name, list)
  })
  return Array.from(groups, ([label, items]) => ({ label, items }))
})

const contentKeys = computed(() => {
  const keys = new Set<string>()
  result.value?.logs.forEach((item) => Object.keys(item.contents).forEach((key) => keys.add(key)))
  return Array.from(keys)
})

const shortcuts = [
  { text: '最近 15 分钟', value: () => shortRange(15) },
  { text: '最近 1 小时', value: () => shortRange(60) },
  { text: '最近 24 小时', value: () => shortRange(24 * 60) },
  { text: '最近 7 天', value: () => shortRange(7 * 24 * 60) },
]

const pad = (value: number) => String(value).padStart(2, '0')

const formatTime = (epoch: number) => {
  const d = new Date(epoch * 1000)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

const summaryOf = (contents: Record<string, string>) =>
  Object.entries(contents).map(([key, value]) => `${key}=${value}`).join('  ')

const loadLogstores = async () => {
  optionsLoading.value = true
  optionsError.value = ''
  try {
    logstores.value = await fetchAllPages('/api/core/sls-logstores/')
    if (!selectedLogstore.value && logstores.value.length) {
      selectedLogstore.value = logstores.value[0].id
    }
  } catch (e: any) {
    optionsError.value = e.response?.data?.detail || e.message || '加载 SLS 登记项失败'
  } finally {
    optionsLoading.value = false
  }
}

const loadTemplates = async (logstore: number | null) => {
  templates.value = []
  selectedTemplate.value = null
  if (!logstore) return
  try {
    templates.value = await fetchAllPages('/api/core/sls-query-templates/', { logstore })
  } catch (e: any) {
    optionsError.value = e.response?.data?.detail || e.message || '加载查询模板失败'
  }
}

const applyTemplate = (id: number | null) => {
  const template = templates.value.find((item) => item.id === id)
  if (!template) return
  query.value = template.query
  timeRange.value = shortRange(Math.max(Math.round(template.time_range / 60), 1))
}

const runQuery = async () => {
  error.value = ''
  if (!selectedLogstore.value) {
    error.value = '请先选择日志库'
    return
  }
  if (!timeRange.value) {
    error.value = '请选择时间范围'
    return
  }

  loading.value = true
  try {
    const res = await querySlsLogs({
      logstore: selectedLogstore.value,
      query: query.value.trim() || '*',
      from_time: Math.floor(timeRange.value[0].getTime() / 1000),
      to_time: Math.floor(timeRange.value[1].getTime() / 1000),
      limit: limit.value,
      reverse: reverse.value,
    })
    result.value = res.data
  } catch (e: any) {
    result.value = null
    error.value = e.response?.data?.error || e.response?.data?.detail || e.message || '查询失败'
  } finally {
    loading.value = false
  }
}

const resetQuery = () => {
  query.value = '*'
  timeRange.value = shortRange(60)
  limit.value = 100
  reverse.value = true
  selectedTemplate.value = null
  result.value = null
  error.value = ''
}

const csvCell = (value: string) => `"${value.replace(/"/g, '""')}"`

const downloadBlob = (content: string, filename: string, mime: string) => {
  const url = URL.createObjectURL(new Blob([content], { type: mime }))
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

const fileStamp = () => new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')

const exportCsv = () => {
  const logs = result.value?.logs ?? []
  if (!logs.length) return
  const keys = contentKeys.value
  const rows = logs.map((item: SlsLogEntry) => [
    formatTime(item.time),
    ...keys.map((key) => item.contents[key] ?? ''),
  ])
  const csv = `\uFEFF${[['time', ...keys], ...rows].map((cols) => cols.map(csvCell).join(',')).join('\r\n')}`
  downloadBlob(csv, `sls-${fileStamp()}.csv`, 'text/csv;charset=utf-8')
}

const exportJson = () => {
  const logs = result.value?.logs ?? []
  if (!logs.length) return
  downloadBlob(JSON.stringify(logs, null, 2), `sls-${fileStamp()}.json`, 'application/json;charset=utf-8')
}

watch(selectedLogstore, (id) => {
  result.value = null
  loadTemplates(id)
})

onMounted(loadLogstores)
</script>

<template>
  <PageLayout title="SLS 日志查询">
    <template #actions>
      <el-button :disabled="!result?.logs.length" @click="exportCsv">导出 CSV</el-button>
      <el-button :disabled="!result?.logs.length" @click="exportJson">导出 JSON</el-button>
    </template>

    <el-alert v-if="optionsError" type="warning" :closable="false" class="block-gap">{{ optionsError }}</el-alert>

    <div class="query-panel">
      <div class="field-row">
        <el-select
          v-model="selectedLogstore"
          placeholder="选择日志库"
          filterable
          :loading="optionsLoading"
          style="width: 260px"
        >
          <el-option-group v-for="group in logstoreGroups" :key="group.label" :label="group.label">
            <el-option v-for="item in group.items" :key="item.id" :label="item.name" :value="item.id" />
          </el-option-group>
        </el-select>

        <el-select
          v-model="selectedTemplate"
          placeholder="查询模板"
          clearable
          :disabled="!templates.length"
          style="width: 180px"
          @change="applyTemplate"
        >
          <el-option v-for="item in templates" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>

        <el-date-picker
          v-model="timeRange"
          type="datetimerange"
          :shortcuts="shortcuts"
          range-separator="至"
          start-placeholder="开始时间"
          end-placeholder="结束时间"
          style="width: 360px"
        />

        <el-select v-model="limit" style="width: 110px">
          <el-option :value="20" label="20 条" />
          <el-option :value="50" label="50 条" />
          <el-option :value="100" label="100 条" />
        </el-select>

        <el-switch v-model="reverse" active-text="倒序" inactive-text="正序" />
      </div>

      <el-input
        v-model="query"
        type="textarea"
        :rows="3"
        placeholder="SLS 查询语句，例如：level: ERROR and host: SW01"
        class="query-input"
      />

      <div class="action-row">
        <el-button @click="resetQuery">重置</el-button>
        <el-button type="primary" :loading="loading" @click="runQuery">查询</el-button>
      </div>
    </div>

    <el-alert v-if="error" type="error" :closable="false" class="block-gap">{{ error }}</el-alert>

    <div v-if="!logstores.length && !optionsLoading" class="result-area">
      <el-empty description="尚未登记 SLS 日志库，请先在后台维护 Project / Logstore" />
    </div>

    <div v-else class="result-area">
      <div v-if="result" class="summary">
        <span>命中 <b>{{ result.total }}</b> 条</span>
        <span>本次返回 <b>{{ result.logs.length }}</b> 条</span>
        <span>耗时 <b>{{ result.elapsed_ms }}</b> ms</span>
        <el-tag v-if="!result.completed" type="warning" size="small">结果被条数截断</el-tag>
      </div>

      <div v-if="result?.logs.length" class="table-wrapper">
        <DataTable :table-key="TABLE_KEYS.slsQuery" :data="result.logs">
          <DataColumn type="expand" label="">
            <template #default="{ row }">
              <div class="detail">
                <div v-for="(value, key) in row.contents" :key="key" class="detail-row">
                  <span class="detail-key">{{ key }}</span>
                  <span class="detail-value">{{ value }}</span>
                </div>
              </div>
            </template>
          </DataColumn>
          <DataColumn prop="time" label="时间" width="180">
            <template #default="{ row }">{{ formatTime(row.time) }}</template>
          </DataColumn>
          <DataColumn prop="contents" label="日志内容" min-width="480">
            <template #default="{ row }">
              <span class="log-line">{{ summaryOf(row.contents) }}</span>
            </template>
          </DataColumn>
        </DataTable>
      </div>

      <el-empty v-else-if="result" description="该时间范围内没有匹配的日志" />
      <el-empty v-else description="选择日志库与时间范围后开始查询" />
    </div>
  </PageLayout>
</template>

<style scoped>
.block-gap { margin-bottom: 12px; flex-shrink: 0; }
.query-panel { background: var(--el-bg-color); border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 14px; margin-bottom: 12px; flex-shrink: 0; }
.field-row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; }
.query-input { margin-bottom: 10px; }
.action-row { display: flex; justify-content: flex-end; gap: 10px; }
.result-area { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.summary { display: flex; gap: 18px; align-items: center; margin-bottom: 10px; flex-shrink: 0; font-size: 13px; color: var(--el-text-color-regular); }
.summary b { font-family: monospace; color: var(--el-text-color-primary); }
.table-wrapper { flex: 1; min-height: 0; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.detail { padding: 4px 0 4px 48px; }
.detail-row { display: flex; gap: 12px; line-height: 22px; font-size: 12px; }
.detail-key { flex-shrink: 0; width: 180px; color: var(--el-text-color-secondary); font-family: monospace; }
.detail-value { color: var(--el-text-color-regular); word-break: break-all; }
.log-line { font-family: monospace; font-size: 12px; }
</style>
