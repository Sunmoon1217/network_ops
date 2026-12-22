<script setup lang="ts">
import VChart from 'vue-echarts'

defineProps<{
  option: any
  height?: string
}>()

const emit = defineEmits<{
  (e: 'chart-click', params: any): void
}>()
</script>

<template>
  <el-card class="chart-card" shadow="hover">
    <v-chart :option="option" autoresize :style="{ height: height || '280px' }" @click="emit('chart-click', $event)" />
  </el-card>
</template>

<style scoped>
.chart-card :deep(.el-card__body) { padding: 12px; }
</style>
