import { markRaw } from 'vue'
import { use } from 'echarts/core'
import { PieChart, BarChart, GaugeChart } from 'echarts/charts'
import { TitleComponent, TooltipComponent, LegendComponent, GridComponent, GraphicComponent, DataZoomComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([PieChart, BarChart, GaugeChart, TitleComponent, TooltipComponent, LegendComponent, GridComponent, GraphicComponent, DataZoomComponent, CanvasRenderer])

/**
 * 图表系列色板（canvas 不读 CSS 变量，取中间调饱和色，亮暗两种底色上都成立；
 * 与大屏 stylevar 的点缀色同族）。图表配色随主题切换由页面重建 option 实现。
 */
export const COLORS = ['#2ea8e0', '#3dc98e', '#f2b544', '#ef6f7e', '#8f7ff7', '#22c0d0', '#5a8ff0', '#e07bb8', '#9ccc3d', '#e0813f']

/** 从主题 CSS 变量读当前模式下的图表骨架色（每次构建 option 时现取） */
const cssVar = (name: string, fallback: string): string =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback

export const chartTheme = () => ({
  textPrimary: cssVar('--el-text-color-primary', '#303133'),
  textSecondary: cssVar('--el-text-color-secondary', '#909399'),
  axisLine: cssVar('--el-border-color', '#dcdfe6'),
  splitLine: cssVar('--el-border-color-lighter', '#ebeef5'),
  tooltipBg: cssVar('--el-bg-color-overlay', '#ffffff'),
  tooltipBorder: cssVar('--el-border-color-light', '#e4e7ed'),
})

export const lookup = (map: Record<string, string>, key: string, fallback = '未知'): string => {
  return map[key] ?? fallback
}

export const mapItems = (arr: { name: string; value: number }[]) => {
  return arr.map(i => ({ name: i.name || '未知', value: i.value }))
}

export const pieOpt = (title: string, items: { name: string; value: number }[], radius = ['40%', '70%']) => {
  const t = chartTheme()
  return markRaw({
    title: { text: title, left: 'center', textStyle: { fontSize: 13, fontWeight: 600, color: t.textPrimary } },
    tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)', backgroundColor: t.tooltipBg, borderColor: t.tooltipBorder, textStyle: { color: t.textPrimary } },
    color: COLORS,
    series: [{
      type: 'pie', radius, center: ['50%', '55%'],
      label: { fontSize: 11, color: t.textSecondary },
      data: items.filter(i => i.value > 0),
    }],
  })
}

export const barOpt = (title: string, categories: string[], values: number[], horizontal = false) => {
  const t = chartTheme()
  const axis = horizontal
    ? { xAxis: { type: 'value' }, yAxis: { type: 'category', data: categories, axisLabel: { fontSize: 11 } } }
    : { xAxis: { type: 'category', data: categories, axisLabel: { rotate: 30, fontSize: 10 } }, yAxis: { type: 'value' } }
  const themedAxis: any = {}
  for (const [name, conf] of Object.entries(axis)) {
    themedAxis[name] = {
      ...conf,
      axisLabel: { ...(conf as any).axisLabel, color: t.textSecondary },
      axisLine: { lineStyle: { color: t.axisLine } },
      splitLine: { lineStyle: { color: t.splitLine } },
    }
  }
  return markRaw({
    title: { text: title, left: 'center', textStyle: { fontSize: 13, fontWeight: 600, color: t.textPrimary } },
    tooltip: { trigger: 'axis', backgroundColor: t.tooltipBg, borderColor: t.tooltipBorder, textStyle: { color: t.textPrimary } },
    color: COLORS,
    grid: { top: 40, bottom: 50, left: horizontal ? 80 : 40, right: 20 },
    ...themedAxis,
    series: [{ type: 'bar', data: values, barMaxWidth: 32, itemStyle: { borderRadius: [4, 4, 0, 0] } }],
  })
}

export const gaugeOpt = (title: string, value: number, max: number) => {
  const t = chartTheme()
  return markRaw({
    title: { text: title, left: 'center', textStyle: { fontSize: 13, fontWeight: 600, color: t.textPrimary } },
    series: [{
      type: 'gauge', center: ['50%', '60%'], radius: '80%',
      progress: { show: true, width: 14 },
      axisLine: { lineStyle: { width: 14, color: [1, t.splitLine] } },
      axisTick: { show: false },
      splitLine: { show: false },
      axisLabel: { show: false },
      pointer: { show: false },
      detail: { valueAnimation: true, fontSize: 22, fontWeight: 700, offsetCenter: [0, '10%'], formatter: `{value}/${max}`, color: t.textPrimary },
      data: [{ value }],
      max,
    }],
  })
}

// 空数据占位 option：标题 + center 文字「暂无数据」
export const emptyOpt = (title: string) => {
  const t = chartTheme()
  return markRaw({
    title: { text: title, left: 'center', textStyle: { fontSize: 13, fontWeight: 600, color: t.textPrimary } },
    graphic: [{
      type: 'text', left: 'center', top: 'middle',
      style: { text: '暂无数据', fill: t.textSecondary, fontSize: 14 },
    }],
  })
}

export const lineOpt = (title: string, xData: string[], yData: number[], unit = '') => {
  const t = chartTheme()
  return markRaw({
    title: { text: title, left: 'center', textStyle: { fontSize: 13, fontWeight: 600, color: t.textPrimary } },
    tooltip: { trigger: 'axis', formatter: (params: any) => `${params[0].axisValue}: ${params[0].value}${unit}`, backgroundColor: t.tooltipBg, borderColor: t.tooltipBorder, textStyle: { color: t.textPrimary } },
    color: COLORS,
    grid: { top: 40, bottom: 30, left: 50, right: 20 },
    xAxis: { type: 'category', data: xData, axisLabel: { fontSize: 10, color: t.textSecondary }, axisLine: { lineStyle: { color: t.axisLine } } },
    yAxis: { type: 'value', axisLabel: { formatter: `{value}${unit}`, color: t.textSecondary }, splitLine: { lineStyle: { color: t.splitLine } } },
    series: [{
      type: 'line',
      data: yData,
      smooth: true,
      areaStyle: { opacity: 0.15 },
      itemStyle: { borderRadius: [4, 4, 0, 0] },
    }],
  })
}


/** 时间分桶柱状图（SLS 直方图）：tooltip 显示区间与条数 */
export const timeHistogramOpt = (
  title: string,
  buckets: { from: number; to: number; count: number }[],
  formatLabel: (epoch: number) => string,
) => {
  const t = chartTheme()
  return markRaw({
    title: { text: title, left: 'center', textStyle: { fontSize: 13, fontWeight: 600, color: t.textPrimary } },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      formatter: (params: any) => {
        const bucket = buckets[params[0]?.dataIndex ?? 0]
        return bucket ? `${formatLabel(bucket.from)} ~ ${formatLabel(bucket.to)}<br/>日志条数：${bucket.count}<br/>点击柱子缩放该时间段，拖动底部滑块选择区间后点「应用选区」` : ''
      },
      backgroundColor: t.tooltipBg,
      borderColor: t.tooltipBorder,
      textStyle: { color: t.textPrimary },
    },
    color: COLORS,
    grid: { top: 36, bottom: 52, left: 48, right: 16 },
    xAxis: {
      type: 'category',
      data: buckets.map((b) => formatLabel(b.from)),
      axisLabel: { fontSize: 10, color: t.textSecondary, hideOverlap: true },
      axisLine: { lineStyle: { color: t.axisLine } },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      axisLabel: { fontSize: 10, color: t.textSecondary },
      splitLine: { lineStyle: { color: t.splitLine } },
    },
    dataZoom: [
      // inside：滚轮/触摸板平移缩放（不改变选区，仅供查看）；slider：拖动选区间距，页面监听 datazoom 取区间
      { type: 'inside', throttle: 50 },
      { type: 'slider', height: 18, bottom: 6, brushSelect: false },
    ],
    series: [{
      type: 'bar',
      data: buckets.map((b) => b.count),
      barMaxWidth: 32,
      itemStyle: { borderRadius: [3, 3, 0, 0] },
    }],
  })
}
