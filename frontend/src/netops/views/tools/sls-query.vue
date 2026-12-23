<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import ChartCard from '@/components/ChartCard.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import { FullScreen, ScaleToOriginal } from '@element-plus/icons-vue'
import { timeHistogramOpt } from '@/composables/useEcharts'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { fetchAllPages } from '@/utils/fetchAllPages'
import { querySlsLogs } from '@/api/sls'
import { useThemeStore } from '@netops/stores/theme'
import type { SlsLogEntry, SlsLogstore, SlsQueryResult, SlsQueryTemplate } from '@/types'

const themeStore = useThemeStore()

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
const LIMIT_OPTIONS = [20, 50, 100, 200, 500, 1000]
const limit = ref(100)
const limitChoice = ref<number | 'custom'>(100)
const reverse = ref(true)

const optionsLoading = ref(false)
const loading = ref(false)
const tableExpanded = ref(false)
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

/** 系统保留字段（_xxx_ 形式，如 _unixtimestamp_ / _source_ / _ip_）不参与表格展示与 CSV 导出 */
const isVisibleField = (key: string) => !/^_.+_$/.test(key)

const contentKeys = computed(() => {
  const keys = new Set<string>()
  result.value?.logs.forEach((item) =>
    Object.keys(item.contents).forEach((key) => {
      if (isVisibleField(key)) keys.add(key)
    }),
  )
  return Array.from(keys)
})

/** 字符显示宽度：半角 1、全角 2 */
const displayWidth = (value: string) => {
  let width = 0
  for (const char of value) width += (char.codePointAt(0) ?? 0) > 0xff ? 2 : 1
  return width
}

/** 按表头与内容估算列宽（px，限制在 100–360）；用户拖拽过的列宽偏好仍优先 */
const columnDefs = computed(() => {
  const logs = result.value?.logs ?? []
  return contentKeys.value.map((key) => {
    let max = displayWidth(key)
    logs.forEach((item) => {
      const value = item.contents[key]
      if (value) max = Math.max(max, displayWidth(String(value)))
    })
    return { key, minWidth: Math.min(Math.max(max * 8 + 24, 100), 360) }
  })
})

/** SLS 日志字段含 _unixtimestamp_ 时，在最左展示日志时间列 */
const hasLogTime = computed(() => result.value?.logs.some((item) => '_unixtimestamp_' in item.contents) ?? false)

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

/** 把 _unixtimestamp_（epoch 纳秒字符串）转成可读时间；非数字原样返回 */
const formatLogTime = (contents: Record<string, string>) => {
  const raw = contents._unixtimestamp_
  if (!raw) return ''
  const epoch = Number(raw)
  if (!Number.isFinite(epoch)) return raw
  return formatTime(epoch / 1e9)
}

/** 日志时间分布直方图；主题切换时随 CSS 变量重建 option */
const histogramOption = computed(() => {
  void themeStore.isDark
  const buckets = result.value?.histogram?.buckets ?? []
  if (!buckets.length) return null
  return timeHistogramOpt('日志分布', buckets, formatTime)
})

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
    zoomSelection.value = null
  } catch (e: any) {
    result.value = null
    error.value = e.response?.data?.error || e.response?.data?.detail || e.message || '查询失败'
  } finally {
    loading.value = false
  }
}

/** Enter 直接查询，Shift+Enter 换行；输入法组合中的 Enter 不触发查询 */
const handleQueryKeydown = (event: Event | KeyboardEvent) => {
  if (!(event instanceof KeyboardEvent)) return
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return
  event.preventDefault()
  if (!loading.value) runQuery()
}

/** 点击直方图柱子：时间范围缩放到该桶并重新查询 */
const zoomToBucket = (params: { dataIndex?: number }) => {
  if (params.dataIndex === undefined) return
  const bucket = result.value?.histogram?.buckets[params.dataIndex]
  if (!bucket) return
  timeRange.value = [new Date(bucket.from * 1000), new Date(bucket.to * 1000)]
  zoomSelection.value = null
  runQuery()
}

/** 直方图 dataZoom 选区（百分比 0-100）；拖动滑块后待应用的时间区间 */
const zoomSelection = ref<{ start: number; end: number } | null>(null)

const onHistogramZoom = (start: number, end: number) => {
  zoomSelection.value = { start, end }
}

/** 把直方图拖动选区换算成时间范围（按桶 from/to 取整桶边界）并重新查询 */
const applyZoomRange = () => {
  const sel = zoomSelection.value
  const buckets = result.value?.histogram?.buckets ?? []
  if (!sel || !buckets.length) return
  // 百分比是类目轴索引位置（可带小数），上取整保证选中的桶完整落在区间内
  const i = Math.max(0, Math.min(buckets.length - 1, Math.round((sel.start / 100) * (buckets.length - 1))))
  const j = Math.max(0, Math.min(buckets.length - 1, Math.round((sel.end / 100) * (buckets.length - 1))))
  const [lo, hi] = i <= j ? [i, j] : [j, i]
  timeRange.value = [new Date(buckets[lo].from * 1000), new Date(buckets[hi].to * 1000)]
  zoomSelection.value = null
  runQuery()
}

const clearZoomRange = () => {
  zoomSelection.value = null
}

const handleLimitChange = (value: number | 'custom') => {
  if (value !== 'custom') limit.value = value
}

const resetQuery = () => {
  query.value = '*'
  timeRange.value = shortRange(60)
  limitChoice.value = 100
  limit.value = 100
  reverse.value = true
  selectedTemplate.value = null
  result.value = null
  zoomSelection.value = null
  error.value = ''
  tableExpanded.value = false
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
  const withTime = hasLogTime.value
  const header = withTime ? ['time', ...keys] : keys
  const rows = logs.map((item: SlsLogEntry) => [
    ...(withTime ? [formatLogTime(item.contents)] : []),
    ...keys.map((key) => item.contents[key] ?? ''),
  ])
  const csv = `\uFEFF${[header, ...rows].map((cols) => cols.map(csvCell).join(',')).join('\r\n')}`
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

    <div v-show="!tableExpanded" class="query-panel">
      <div class="field-row">
        <div class="field-item">
          <span class="field-label">日志库</span>
          <el-select
            v-model="selectedLogstore"
            placeholder="选择日志库"
            filterable
            :loading="optionsLoading"
            style="width: 240px"
          >
            <el-option-group v-for="group in logstoreGroups" :key="group.label" :label="group.label">
              <el-option v-for="item in group.items" :key="item.id" :label="item.name" :value="item.id" />
            </el-option-group>
          </el-select>
        </div>

        <div class="field-item">
          <span class="field-label">查询模板</span>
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
        </div>

        <div class="field-item field-item-time">
          <span class="field-label">时间范围</span>
          <el-date-picker
            v-model="timeRange"
            type="datetimerange"
            :shortcuts="shortcuts"
            range-separator="至"
            start-placeholder="开始时间"
            end-placeholder="结束时间"
            class="time-picker"
          />
        </div>

        <div class="field-item">
          <span class="field-label">返回条数</span>
          <el-select v-model="limitChoice" style="width: 120px" @change="handleLimitChange">
            <el-option v-for="item in LIMIT_OPTIONS" :key="item" :value="item" :label="item + ' 条'" />
            <el-option value="custom" label="自定义" />
          </el-select>
          <el-input-number
            v-if="limitChoice === 'custom'"
            v-model="limit"
            :min="1"
            :step="50"
            :precision="0"
            :value-on-clear="100"
            controls-position="right"
            style="width: 130px"
          />
        </div>
        <el-switch v-model="reverse" active-text="倒序" inactive-text="正序" />
        <div class="action-row">
          <el-button @click="resetQuery">重置</el-button>
          <el-button type="primary" :loading="loading" @click="runQuery">查询</el-button>
        </div>
      </div>

      <el-input
        v-model="query"
        type="textarea"
        :rows="3"
        placeholder="SLS 查询语句，例如：level: ERROR and host: SW01（Enter 查询，Shift+Enter 换行）"
        class="query-input"
        @keydown="handleQueryKeydown"
      />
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
        <el-tag v-if="result.histogram && !result.histogram.completed" type="warning" size="small">直方图未完整</el-tag>
        <el-button v-if="result.logs.length" class="expand-toggle" size="small" @click="tableExpanded = !tableExpanded">
          <el-icon><ScaleToOriginal v-if="tableExpanded" /><FullScreen v-else /></el-icon>
          {{ tableExpanded ? '收起' : '展开' }}
        </el-button>
      </div>

      <ChartCard
        v-if="histogramOption"
        v-show="!tableExpanded"
        :option="histogramOption"
        height="210px"
        class="histogram-card"
        @chart-click="zoomToBucket"
        @datazoom="onHistogramZoom"
      />
      <div v-if="zoomSelection" v-show="!tableExpanded" class="zoom-hint">
        <span>已选择直方图区间，应用后按该时间段重新查询</span>
        <el-button size="small" @click="clearZoomRange">取消</el-button>
        <el-button type="primary" size="small" @click="applyZoomRange">应用选区</el-button>
      </div>

      <div v-if="result?.logs.length" class="table-wrapper">
        <DataTable :table-key="TABLE_KEYS.slsQuery" :data="result.logs">
          <DataColumn type="expand" label="">
            <template #default="{ row }">
              <div class="detail">
                <div v-for="([key, value]) in Object.entries(row.contents)" :key="key" class="detail-row">
                  <span class="detail-key">{{ key }}</span>
                  <span class="detail-value">{{ value }}</span>
                </div>
              </div>
            </template>
          </DataColumn>
          <DataColumn v-if="hasLogTime" column-key="time" label="时间" width="180">
            <template #default="{ row }">{{ formatLogTime(row.contents) }}</template>
          </DataColumn>
          <!-- 字段动态成列：列 key 带 content. 前缀，避免与 time 等固定列的偏好键冲突 -->
          <DataColumn
            v-for="col in columnDefs"
            :key="col.key"
            :column-key="'content.' + col.key"
            :label="col.key"
            :min-width="col.minWidth"
            show-overflow-tooltip
          >
            <template #default="{ row }">{{ row.contents[col.key] ?? '' }}</template>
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
.field-row { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; }
.field-item { display: flex; align-items: center; gap: 6px; }
.field-label { flex-shrink: 0; font-size: 13px; color: var(--el-text-color-regular); }
.field-item-time { flex-shrink: 0; }
.time-picker { width: 360px; --el-date-editor-datetimerange-width: 360px; }
.query-input { margin-bottom: 10px; }
.action-row { display: flex; gap: 10px; margin-left: auto; }
.expand-toggle { margin-left: auto; }
.result-area { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.summary { display: flex; gap: 18px; align-items: center; margin-bottom: 10px; flex-shrink: 0; font-size: 13px; color: var(--el-text-color-regular); }
.summary b { font-family: monospace; color: var(--el-text-color-primary); }
.histogram-card { flex-shrink: 0; margin-bottom: 10px; }
.zoom-hint { display: flex; gap: 10px; align-items: center; justify-content: flex-end; margin: -4px 0 10px; flex-shrink: 0; font-size: 12px; color: var(--el-text-color-secondary); }
.table-wrapper { flex: 1; min-height: 0; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.detail { padding: 4px 0 4px 48px; }
.detail-row { display: flex; gap: 12px; line-height: 22px; font-size: 12px; }
.detail-key { flex-shrink: 0; width: 180px; color: var(--el-text-color-secondary); font-family: monospace; }
.detail-value { color: var(--el-text-color-regular); word-break: break-all; }
</style>
