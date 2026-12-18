<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import StatCard from '@/components/StatCard.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import DataPagination from '@/components/DataPagination.vue'
import { Refresh } from '@element-plus/icons-vue'
import { useCrudApi } from '@/composables/useCrudApi'
import { getAlarms, getAlarm, getAlarmSummary } from '@/api/alarm'
import type { Alarm, AlarmDetail, AlarmSummary } from '@/types'

const { data: alarms, loading, search, page, pageSize, total, fetchData, refetch, pageParams, resetAndFetch } =
  useCrudApi<Alarm>()

const filterSource = ref('')
const filterSeverity = ref('')
// 接收时间区间；el-date-picker 的 value-format="x" 给的是毫秒时间戳字符串
const timeRange = ref<[string, string] | null>(null)

// 全局统计：顶部卡片 + 来源 / 级别下拉选项（级别按推送原文记录，取值不固定，不在前端写死）
const summary = ref<AlarmSummary | null>(null)
const loadSummary = async () => {
  try {
    summary.value = (await getAlarmSummary()).data
  } catch {
    summary.value = null
  }
}

// 时间范围转 ISO（UTC）发给后端：start / end 是接收时间的闭区间
const toIso = (ts?: string) => (ts ? new Date(Number(ts)).toISOString() : undefined)

const fetchAll = () =>
  fetchData(() =>
    getAlarms(
      pageParams({
        source: filterSource.value || undefined,
        severity: filterSeverity.value || undefined,
        start: toIso(timeRange.value?.[0]),
        end: toIso(timeRange.value?.[1]),
      })
    )
  )

// 筛选变化回到第一页；统计是全局口径，不跟着筛选变
watch([filterSource, filterSeverity, timeRange], resetAndFetch)

onMounted(() => {
  loadSummary()
  fetchAll()
})

const refreshAll = () => {
  loadSummary()
  refetch()
}

const statCards = computed(() => {
  const s = summary.value
  const cards: { label: string; value: number | string; color?: string }[] = [
    { label: '告警总数', value: s?.total ?? '--', color: 'var(--el-color-primary)' },
    { label: '今日新增', value: s?.today ?? '--', color: 'var(--el-color-warning)' },
  ]
  for (const item of s?.by_source ?? []) cards.push({ label: item.label, value: item.count })
  return cards
})

// 级别按推送原文记录（各来源取值不同）：按关键词归到三档配色，认不出的按提示色
const severityTag = (severity: string): 'danger' | 'warning' | 'info' => {
  const s = severity.toLowerCase()
  if (/critical|disaster|fatal|emergency|p1/.test(s)) return 'danger'
  if (/major|high|average|moderate|warning|warn|medium|p2|p3/.test(s)) return 'warning'
  return 'info'
}

// 接口返回 ISO 时间，去掉 T 与毫秒便于阅读
const formatTime = (value: string | null) => (value ? value.replace('T', ' ').slice(0, 19) : '-')

// 详情抽屉
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref<AlarmDetail | null>(null)

const openDetail = async (id: number) => {
  detailVisible.value = true
  detailLoading.value = true
  detail.value = null
  try {
    const res = await getAlarm(id)
    detail.value = res.data
  } catch {
    ElMessage.error('告警详情加载失败')
    detailVisible.value = false
  } finally {
    detailLoading.value = false
  }
}
</script>

<template>
  <PageLayout title="告警">
    <template #actions>
      <el-select v-model="filterSource" placeholder="来源" clearable style="width: 170px">
        <el-option v-for="item in summary?.by_source ?? []" :key="item.value" :label="item.label" :value="item.value" />
      </el-select>
      <el-select v-model="filterSeverity" placeholder="级别" clearable style="width: 120px">
        <el-option v-for="item in summary?.by_severity ?? []" :key="item.value" :label="item.label" :value="item.value" />
      </el-select>
      <el-date-picker
        v-model="timeRange"
        type="datetimerange"
        value-format="x"
        range-separator="至"
        start-placeholder="接收起"
        end-placeholder="接收止"
        style="width: 350px"
      />
      <el-input v-model="search" placeholder="搜索标题 / 对象 / 级别" clearable style="width: 200px" />
      <el-button :icon="Refresh" @click="refreshAll">刷新</el-button>
    </template>

    <div class="summary-row">
      <StatCard
        v-for="card in statCards"
        :key="card.label"
        :label="card.label"
        :value="card.value"
        :color="card.color"
        style="flex: 1; min-width: 150px;"
      />
    </div>

    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.overviewAlarms" :data="alarms" :loading="loading">
        <DataColumn prop="occurred_at" label="发生时间" width="170">
          <template #default="{ row }">{{ formatTime(row.occurred_at) }}</template>
        </DataColumn>
        <DataColumn prop="source_display" label="来源" width="170" show-overflow-tooltip />
        <DataColumn prop="severity" label="级别" width="100">
          <template #default="{ row }">
            <el-tag :type="severityTag(row.severity)" size="small">{{ row.severity || '未分级' }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="subject" label="告警标题" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">{{ row.subject || '-' }}</template>
        </DataColumn>
        <DataColumn prop="target" label="告警对象" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ row.target || '-' }}</template>
        </DataColumn>
        <DataColumn prop="received_at" label="接收时间" width="170">
          <template #default="{ row }">{{ formatTime(row.received_at) }}</template>
        </DataColumn>
        <DataColumn label="操作" width="80" fixed="right" align="center">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="openDetail(row.id)">详情</el-button>
          </template>
        </DataColumn>
      </DataTable>
    </div>
    <DataPagination v-model:page="page" v-model:page-size="pageSize" :total="total" @change="refetch" />

    <el-drawer v-model="detailVisible" title="告警详情" size="40%">
      <div v-loading="detailLoading" class="detail">
        <template v-if="detail">
          <el-descriptions :column="1" border size="small">
            <el-descriptions-item label="来源">{{ detail.source_display }}</el-descriptions-item>
            <el-descriptions-item label="级别">
              <el-tag :type="severityTag(detail.severity)" size="small">{{ detail.severity || '未分级' }}</el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="告警标题">{{ detail.subject || '-' }}</el-descriptions-item>
            <el-descriptions-item label="告警对象">{{ detail.target || '-' }}</el-descriptions-item>
            <el-descriptions-item label="发生时间">{{ formatTime(detail.occurred_at) }}</el-descriptions-item>
            <el-descriptions-item label="接收时间">{{ formatTime(detail.received_at) }}</el-descriptions-item>
          </el-descriptions>

          <div class="section-title">原始报文</div>
          <pre class="payload-block">{{ JSON.stringify(detail.payload, null, 2) }}</pre>
        </template>
      </div>
    </el-drawer>
  </PageLayout>
</template>

<style scoped>
.summary-row { display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 12px; flex-shrink: 0; }
.table-wrapper { flex: 1; min-height: 0; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.detail { min-height: 120px; }
.section-title { margin: 16px 0 8px; font-size: 0.95rem; font-weight: 600; }
.payload-block {
  margin: 0; padding: 10px; max-height: 420px; overflow: auto;
  background: var(--el-fill-color-light); border-radius: 6px;
  font-size: 12px; white-space: pre-wrap; word-break: break-all;
}
</style>
