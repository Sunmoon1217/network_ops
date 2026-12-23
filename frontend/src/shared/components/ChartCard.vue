<script setup lang="ts">
import VChart from 'vue-echarts'

defineProps<{
  option: any
  height?: string
}>()

const emit = defineEmits<{
  (e: 'chart-click', params: any): void
  (e: 'datazoom', start: number, end: number): void
}>()

/** dataZoom 事件：取百分比区间（0-100），兼容滚轮 inside 与 slider 拖动两种来源 */
const handleDataZoom = (e: any) => {
  const dz = Array.isArray(e.batch) ? e.batch[0] : e
  const start = dz?.start ?? dz?.startValue
  const end = dz?.end ?? dz?.endValue
  if (typeof start !== 'number' || typeof end !== 'number') return
  emit('datazoom', start, end)
}
</script>

<template>
  <el-card class="chart-card" shadow="hover">
    <v-chart :option="option" autoresize :style="{ height: height || '280px' }" @click="emit('chart-click', $event)" @datazoom="handleDataZoom" />
  </el-card>
</template>

<style scoped>
.chart-card :deep(.el-card__body) { padding: 12px; }
</style>
