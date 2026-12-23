<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { getDashboard } from '@/api/dashboard'
import type { InspectItem, InspectionGroup, InspectionSection, InspectionSummaryValue } from '@dashboard/types'
import { useInterval } from '@dashboard/utils/timer'

const EMPTY = '暂无数据'

// 四路分组：汇总（dashboard_overview，后端物化的三类汇总）+ 三类明细（group 即巡检目标 topic）
const GROUPS: { group: InspectionGroup; label: string }[] = [
  { group: 'dashboard_overview', label: '汇总' },
  { group: 'device', label: '设备' },
  { group: 'dwdm', label: 'DWDM' },
  { group: 'ext_line', label: '专线' },
]

const sections = ref<InspectionSection[]>(GROUPS.map((item) => ({ ...item, items: [], summary: null })))
const loadError = ref('')

const num = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null

const peak = (section: InspectionSection): number | null =>
  section.summary?.max ?? (section.items.length ? Math.max(...section.items.map((item) => num(item.max) ?? 0)) : null)

const avg = (section: InspectionSection): number | null => {
  if (section.summary) return section.summary.avg
  const rows = section.items.map((item) => num(item.avg)).filter((value): value is number => value !== null)
  return rows.length ? rows.reduce((sum, value) => sum + value, 0) / rows.length : null
}

const pct = (value: number | null, digits = 1): string =>
  value === null ? EMPTY : `${value.toFixed(digits)}%`

const overview = computed(() => sections.value[0])
const topics = computed(() => sections.value.slice(1))
const topMax = computed(() =>
  [...overview.value.items].sort((a, b) => (num(b.max) ?? 0) - (num(a.max) ?? 0)).slice(0, 5),
)

const fetchData = async () => {
  try {
    // 后端 write_inspection 按 topic 物化 inspection/<topic>/list|summary + dashboard_overview 汇总行，四路并行拉取
    const rows = await Promise.all(GROUPS.map((item) => getDashboard({ panel: 'inspection', group: item.group })))
    sections.value = GROUPS.map((item, index) => ({
      ...item,
      items: (rows[index].find((row) => row.name === 'list')?.list_value ?? []) as InspectItem[],
      summary: (rows[index].find((row) => row.name === 'summary')?.value ?? null) as InspectionSummaryValue | null,
    }))
    loadError.value = ''
  } catch (error) {
    console.error('[dashboard] 巡检数据获取失败:', error)
    loadError.value = '巡检数据获取失败'
  }
}

const { start } = useInterval(fetchData, 5 * 60 * 1000, true)

onMounted(() => {
  start()
})
</script>

<template>
  <div class="container">
    <div class="summary">
      <h4>巡检结果概览</h4>
      <p v-if="loadError" class="error">{{ loadError }}</p>
      <p v-else>已巡检目标 {{ overview.items.length }} 个 · 整体日均 {{ pct(avg(overview)) }} · 全局峰值 {{ pct(peak(overview), 0) }}</p>
    </div>
    <div class="topics">
      <article v-for="topic in topics" :key="topic.group" class="topic-card">
        <div class="item-head"><h5>{{ topic.label }}</h5><span class="status-badge ok">{{ peak(topic) === null ? EMPTY : `${peak(topic)}%` }}</span></div>
        <p class="item-summary">目标 {{ topic.items.length }} 个 · 日均 {{ pct(avg(topic)) }}</p>
      </article>
    </div>
    <div class="items">
      <article class="item-card">
        <div class="item-head"><h5>全局峰值</h5><span class="status-badge ok">{{ peak(overview) === null ? EMPTY : `${peak(overview)}%` }}</span></div>
        <p class="item-summary">全部巡检目标中的最高指标值</p>
      </article>
      <article class="item-card">
        <div class="item-head"><h5>峰值 TOP5</h5><span class="status-badge ok">{{ topMax.length }} 个</span></div>
        <div v-if="!topMax.length" class="empty">暂无巡检数据</div>
        <div v-for="item in topMax" :key="item.name" class="top-row">
          <span :title="item.name">{{ item.name }}</span>
          <strong>{{ num(item.max) ?? '--' }}%</strong>
        </div>
      </article>
    </div>
  </div>
</template>

<style scoped>
.container { height: 100%; display: grid; grid-template-rows: auto auto 1fr; gap: 8px; min-height: 0; }

.summary {
  border: 1px solid rgba(111, 244, 255, 0.16);
  border-radius: 12px;
  padding: 8px 10px;
  background: rgba(255, 255, 255, 0.03);
}

.summary h4 { margin: 0; font-size: 14px; color: #eaf6ff; }
.summary p { margin: 6px 0 0; font-size: 12px; color: #b6d7ef; }
.summary p.error { color: #ffb7c3; }

.topics { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }

.topic-card {
  border: 1px solid rgba(111, 244, 255, 0.16);
  border-radius: 12px;
  padding: 8px 10px;
  background: rgba(255, 255, 255, 0.03);
  overflow: hidden;
}

.item-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.item-head h5 { margin: 0; font-size: 13px; color: #ecf7ff; }

.status-badge {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  color: #9af3cb;
  border: 1px solid rgba(61, 222, 159, 0.4);
  background: rgba(61, 222, 159, 0.12);
}

.items { display: grid; grid-template-columns: 0.8fr 1.2fr; gap: 8px; min-height: 0; }

.item-card {
  border: 1px solid rgba(111, 244, 255, 0.16);
  border-radius: 12px;
  padding: 10px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.045), rgba(255, 255, 255, 0.02));
  overflow: hidden;
}

.item-summary { margin: 8px 0 0; font-size: 12px; line-height: 1.5; color: #cfe8ff; }
.topic-card .item-summary { margin-top: 6px; }
.empty { margin-top: 12px; font-size: 12px; color: #88a9c8; }

.top-row {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 0;
  font-size: 12px;
  color: #d7ecfb;
  border-bottom: 1px solid rgba(111, 244, 255, 0.1);
}

.top-row span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.top-row strong { color: #6ff4ff; }
</style>
