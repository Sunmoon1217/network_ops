<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { getLinkSeries } from '@/api/dashboard'
import type { ChartDataGroup, LinkChartMeta, LinkPoint, LinkTargetMeta, LinkTypeMeta } from '@dashboard/types'
import LineCharts from '@dashboard/ui/LineCharts.vue'
import { useInterval } from '@dashboard/utils/timer'
import { linkHealth } from '@dashboard/utils/linkHealth'

// 链路类型：总览卡片按它聚合；折线图仍按 CHARTS 里每张图声明的 scope 分组
const LINK_TYPES: LinkTypeMeta[] = [
  { slug: 'internet', label: '互联网链路' },
  { slug: 'third_party', label: '三方/人行专线' },
  { slug: 'wan', label: '广域网链路' },
  { slug: 'firewall', label: '防火墙链路' },
]

// 每张图自行声明采集的 scope 列表（slug → 中文名）：后端只存采集目标，不再下发面板配置
const CHARTS: LinkChartMeta[] = [
  {
    id: 'internet',
    label: '互联网链路使用率',
    scopes: [
      { slug: 'ipv4', label: 'IPv4 互联网链路' },
      { slug: 'ipv6', label: 'IPv6 互联网链路' },
    ],
  },
  { id: 'firewall', label: '防火墙链路使用率', scopes: [{ slug: 'fwlink', label: '防火墙链路' }] },
]
const SCOPE_LABELS: Record<string, string> = Object.fromEntries(
  CHARTS.flatMap((chart) => chart.scopes.map((scope) => [scope.slug, scope.label] as const)),
)

const points = ref<LinkPoint[]>([])
const targets = ref<LinkTargetMeta[]>([])
const loadError = ref('')
const refreshedAt = ref<string | null>(null)
const timeAxis = computed(() => points.value.map((point) => point.time))

const labelOf = (subject: string) => targets.value.find((item) => item.subject === subject)?.label ?? subject
const scopeLabel = (scope: string) => SCOPE_LABELS[scope] ?? scope

// 配置里 disabled 的不画；配置还没到（缓存缺失）时不过滤，避免整块空白
const visibleKeys = computed(() => {
  const keys = new Set<string>()
  targets.value
    .filter((item) => item.enabled)
    .forEach((item) => keys.add(`${item.scope}/${item.subject}`))
  return keys
})
const isVisible = (scope: string, subject: string) =>
  targets.value.length === 0 || visibleKeys.value.has(`${scope}/${subject}`)

const values = computed(() =>
  points.value.flatMap((point) =>
    Object.entries(point.data).flatMap(([scope, scoped]) =>
      Object.entries(scoped)
        .filter(([subject]) => isVisible(scope, subject))
        .map(([, value]) => value)
        .filter((value): value is number => typeof value === 'number' && Number.isFinite(value)),
    ),
  ),
)
const peak = computed(() => (values.value.length ? Math.max(...values.value) : null))
const subjectCount = computed(() => {
  const subjects = new Set<string>()
  points.value.forEach((point) =>
    Object.entries(point.data).forEach(([scope, scoped]) => {
      Object.keys(scoped).forEach((subject) => {
        if (isVisible(scope, subject)) subjects.add(`${scope}/${subject}`)
      })
    }),
  )
  return subjects.size
})

// 总览卡片按 LINK_TYPES 顺序统计 enabled 的链路数与健康度；meta 未到时回退到空（不显示伪零）
const typeCounts = computed<Array<{ slug: string; label: string; count: number; health: number | null }>>(() => {
  if (!targets.value.length) return []
  const grouped: Record<string, number> = {}
  for (const t of targets.value.filter((item) => item.enabled)) grouped[t.link_type] = (grouped[t.link_type] ?? 0) + 1
  return LINK_TYPES.map(({ slug, label }) => {
    // 该类型的链路键集合：健康度只统计这些 scope/subject 的采样
    const keys = new Set(
      targets.value
        .filter((item) => item.enabled && item.link_type === slug)
        .map((item) => `${item.scope}/${item.subject}`),
    )
    return { slug, label, count: grouped[slug] ?? 0, health: linkHealth(points.value, keys).health }
  })
})
const totalLinks = computed(() => typeCounts.value.reduce((sum, s) => sum + s.count, 0))

// 后端返回的 EAV：{time, data: {scope: {subject: value}}}；系列按实际出现的 subject 动态生成。
const toGroups = (scopeIds: string[]): ChartDataGroup[] =>
  scopeIds.map((scope) => {
    const subjects = Array.from(
      new Set(points.value.flatMap((point) => Object.keys(point.data[scope] ?? {}))),
    ).filter((subject) => isVisible(scope, subject))
    return {
      title: scopeLabel(scope),
      data: subjects.map((subject) => ({
        name: labelOf(subject),
        value: points.value.map((point) => {
          const value = point.data[scope]?.[subject]
          // LineCharts 把 -1 转 null；后端未采到的样本 value 为 null，不能当成 0 画出来
          return typeof value === 'number' && Number.isFinite(value) ? value : -1
        }),
      })),
    }
  })

// 每张图的 scope 归属来自本地 CHARTS 常量；空数据时 LineCharts 渲染空坐标系框架
const panelGroups = computed(() =>
  CHARTS.map((panel) => ({ panel, groups: toGroups(panel.scopes.map((scope) => scope.slug)) })),
)

const fetchLinks = async () => {
  try {
    const { rows, meta } = await getLinkSeries()
    if (meta) {
      targets.value = meta.targets
      refreshedAt.value = meta.refreshed_at
    }
    const next = rows
      .filter((row) => row.name.startsWith('bandwidth-'))
      .map((row) => row.list_value?.[0] as LinkPoint | undefined)
      .filter((point): point is LinkPoint => Boolean(point?.data))
    // 全量取：新数据到达前保留旧值，空结果不覆盖（避免图表卸载重建）
    if (next.length) points.value = next
    loadError.value = ''
  } catch (error) {
    console.error('[dashboard] 链路数据获取失败:', error)
    loadError.value = '链路数据获取失败'
  }
}

const { start } = useInterval(fetchLinks, 5 * 60 * 1000, true)

onMounted(() => {
  start()
})
</script>

<template>
  <div class="container">
    <section class="items link-statistics">
      <div class="stats-title">
        <h4>链路运行总览</h4>
        <p>近 3 小时带宽峰值采样</p>
      </div>
      <!-- 总数卡片：按 meta.targets 统计 enabled 的链路总数 -->
      <div class="stats-total">
        <span>监控链路总数</span>
        <strong>{{ typeCounts.length ? totalLinks : '--' }}</strong>
      </div>
      <!-- 类型分类卡片：互联网 / 三方·人行专线 / 广域网 / 防火墙 -->
      <div class="stats-list">
        <article v-for="s in typeCounts" :key="s.slug" class="stats-card">
          <div class="stats-head"><span>{{ s.label }}</span><strong>{{ s.count }}</strong></div>
          <div class="stats-meta">
            <span>健康度</span>
            <span>{{ s.health === null ? '--' : (s.health * 100).toFixed(1) + '%' }}</span>
          </div>
        </article>
        <!-- meta 还没到时不渲染伪零卡片，保持骨架安静 -->
      </div>
      <!-- 采样 + 峰值保留在下方，不再占主要位置 -->
      <div class="stats-meta-row">
        <span>采样点 {{ points.length }}</span>
        <span>峰值 {{ peak === null ? '--' : peak.toFixed(1) + '%' }}</span>
      </div>
      <p v-if="loadError" class="error">{{ loadError }}</p>
      <p v-else-if="!points.length" class="hint">近 3 小时暂无链路采样</p>
      <p v-else-if="!refreshedAt" class="hint" style="color: var(--el-color-warning, #e6a23c)">数据未更新，显示上一次结果</p>
    </section>
    <div v-for="item in panelGroups" :key="item.panel.id" class="items linechart">
      <h4>{{ item.panel.label }}</h4>
      <!-- LineCharts 始终渲染：空数据时显示空坐标系框架 -->
      <LineCharts :data="item.groups" :xAxisData="timeAxis" />
    </div>
  </div>
</template>

<style scoped>
.container {
  height: 100%;
  display: grid;
  grid-template-rows: 1fr 1fr;
  grid-template-columns: 2fr 8fr;
  gap: 0.3rem;
  overflow: hidden;
}

.link-statistics {
  grid-row: span 2;
  padding: 10px;
  display: grid;
  gap: 8px;
  grid-template-rows: auto auto 1fr;
  align-content: start;
}

.stats-title h4 { margin: 0; font-size: 15px; }
.stats-title p { margin: 4px 0 0; font-size: 12px; color: var(--muted); }

.stats-total {
  border: 1px solid rgba(111, 244, 255, 0.14);
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.03);
  padding: 8px 10px;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  color: #b8d5ec;
  font-size: 12px;
}

.stats-total strong { color: #6ff4ff; font-size: 26px; line-height: 1; }
.stats-list { display: grid; gap: 8px; align-content: start; }

.stats-card {
  border: 1px solid rgba(111, 244, 255, 0.14);
  border-radius: 12px;
  padding: 9px 10px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.04), rgba(255, 255, 255, 0.02));
}

.stats-head { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; font-size: 13px; }
.stats-head strong { color: #34c8ff; font-size: 20px; line-height: 1; }
.stats-meta { margin-top: 6px; display: flex; justify-content: space-between; gap: 8px; font-size: 12px; color: #cfe8ff; }
.stats-meta-row { margin-top: 4px; display: flex; justify-content: space-between; font-size: 11px; color: #88a9c8; }
.error { margin: 0; font-size: 11px; color: #ffb7c3; }
.hint { margin: 0; font-size: 11px; color: #88a9c8; }

.items { flex: 1; border: 1px solid var(--line); border-radius: 16px; min-height: 0; }
.linechart { display: flex; flex-direction: column; padding: 10px; gap: 8px; }
.linechart h4 { margin: 0; font-size: 14px; color: #d7efff; }
.chart-empty { flex: 1; display: grid; place-items: center; font-size: 12px; color: #88a9c8; }
</style>
