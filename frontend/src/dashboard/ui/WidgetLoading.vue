<script setup lang="ts">
import { Loading } from '@element-plus/icons-vue'

defineProps<{ absolute?: boolean }>()
</script>

<template>
  <el-icon class="widget-loading is-loading" :class="{ absolute }"><Loading /></el-icon>
</template>

<style scoped>
.widget-loading {
  font-size: 16px;
  color: #34c8ff;
  pointer-events: none;
}

.widget-loading.absolute {
  position: absolute;
  top: 8px;
  right: 10px;
  z-index: 6;
}
</style>
