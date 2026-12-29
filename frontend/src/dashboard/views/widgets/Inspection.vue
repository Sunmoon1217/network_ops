<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { getDashboard } from '@/api/dashboard'
import type { InspectItem, InspectionGroup, InspectionSection, InspectionSummaryValue } from '@dashboard/types'
import { useInterval } from '@dashboard/utils/timer'
const emit = defineEmits<{ loading: [value: boolean]; error: [value: string] }>()

const EMPTY = '暂无数据'

// 四路分组：汇总（dashboard_overview，后端物化的三类汇总）+ 三类明细（group 即巡检目标 topic）
const GROUPS: { group: InspectionGroup; label: string }[] = [
  { group: 'dashboard_overview', label: '汇总' },
  { group: 'device', label: '设备' },
  { group: 'dwdm', label: '波分' },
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

const statPct = (section: InspectionSection): string => {
  const value = avg(section)
  return value === null ? '0' : pct(value)
}

const overview = computed(() => sections.value[0])
const topics = computed(() => sections.value.slice(1))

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
  } finally {
    emit('error', loadError.value)
    emit('loading', false)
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
      <p>巡检目标 {{ overview.items.length }} 个 · 统计结果 {{ statPct(overview) }}</p>
    </div>
    <div class="topics">
      <article v-for="topic in topics" :key="topic.group" class="topic-card">
        <div class="item-head">
          <span class="topic-dot"></span>
          <h5>{{ topic.label }}</h5>
          <span class="status-badge ok">{{ peak(topic) === null ? EMPTY : `${peak(topic)}%` }}</span>
        </div>
        <p class="topic-summary">
          <span class="summary-item">巡检目标 <strong>{{ topic.items.length }}</strong><small>个</small></span>
          <span class="summary-item">统计结果 <strong>{{ statPct(topic) }}</strong></span>
        </p>
      </article>
    </div>
  </div>
</template>

<style scoped>
.container { position: relative; height: 100%; display: grid; grid-template-rows: 1fr 2fr; gap: 8px; min-height: 0; }

.summary {
  border: 1px solid rgba(111, 244, 255, 0.16);
  border-radius: 12px;
  padding: 10px 12px;
  background: rgba(255, 255, 255, 0.03);
  display: flex;
  flex-direction: column;
  justify-content: center;
}

.summary h4 { margin: 0; font-size: 14px; color: #eaf6ff; }
.summary p { margin: 6px 0 0; font-size: 12px; color: #b6d7ef; }

.topics { display: grid; grid-template-columns: repeat(3, 1fr); grid-template-rows: 1fr; gap: 8px; }

.topic-card {
  position: relative;
  border: 1px solid rgba(111, 244, 255, 0.16);
  border-radius: 12px;
  padding: 10px 12px;
  background: rgba(255, 255, 255, 0.03);
  display: flex;
  flex-direction: column;
  justify-content: flex-start;
  gap: 10px;
  overflow: hidden;
  transition: border-color 0.2s, box-shadow 0.2s;
}

.topic-card::before {
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  width: 3px;
  height: 100%;
  background: linear-gradient(180deg, #34c8ff, transparent);
}

.topic-card:hover {
  border-color: rgba(111, 244, 255, 0.45);
  box-shadow: 0 0 18px rgba(52, 200, 255, 0.18);
}

.item-head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding-bottom: 8px;
  border-bottom: 1px solid rgba(111, 244, 255, 0.1);
}

.topic-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #34c8ff;
  box-shadow: 0 0 8px rgba(52, 200, 255, 0.8);
}

.item-head h5 { margin: 0; flex: 1; font-size: 14px; font-weight: 600; letter-spacing: 1px; color: #ecf7ff; }

.status-badge {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  color: #9af3cb;
  border: 1px solid rgba(61, 222, 159, 0.4);
  background: rgba(61, 222, 159, 0.12);
}

.topic-summary {
  flex: 1;
  min-height: 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  gap: 14px;
  font-size: 12px;
  letter-spacing: 0.5px;
  color: #a8cce6;
  font-variant-numeric: tabular-nums;
}

.summary-item { display: inline-flex; align-items: baseline; gap: 4px; white-space: nowrap; }

.summary-item strong {
  font-size: 22px;
  font-weight: 700;
  line-height: 1;
  color: #6ff4ff;
  text-shadow: 0 0 10px rgba(52, 200, 255, 0.35);
}

.summary-item small { font-size: 11px; color: #9ec5df; }
</style>
