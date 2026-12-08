<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageLayout from '@/components/PageLayout.vue'
import TaskListPanel from './TaskListPanel.vue'
import MonitorPanel from './MonitorPanel.vue'

// 任务列表 + 运行监控合并成一个页面，顶层 Tab 切换；tab 状态同步到
// ?tab=status 查询参数，旧路径 /monitor/status 重定向过来能直达运行监控。
const route = useRoute()
const router = useRouter()
const activeTab = ref(route.query.tab === 'status' ? 'status' : 'tasks')

watch(() => route.query.tab, (tab) => {
  activeTab.value = tab === 'status' ? 'status' : 'tasks'
})

const switchTab = (name: string | number) => {
  router.replace({ query: { ...route.query, tab: name === 'status' ? 'status' : undefined } })
}
</script>

<template>
  <PageLayout title="任务监控">
    <el-tabs v-model="activeTab" class="merged-tabs" @tab-change="switchTab">
      <el-tab-pane label="任务列表" name="tasks">
        <TaskListPanel v-if="activeTab === 'tasks'" />
      </el-tab-pane>
      <el-tab-pane label="运行监控" name="status">
        <MonitorPanel v-if="activeTab === 'status'" />
      </el-tab-pane>
    </el-tabs>
  </PageLayout>
</template>

<style scoped>
.merged-tabs { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.merged-tabs :deep(.el-tabs__content) { flex: 1; min-height: 0; overflow: auto; }
.merged-tabs :deep(.el-tab-pane) { height: 100%; }
</style>
