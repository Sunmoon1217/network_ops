<script setup lang="ts">
/**
 * 边界可达链路大表（/tools/internet-boundary）：以边界设备（Device.hostname 命中 BR / LLB）
 * 上的非全零 VIP 为基准，反查关联域名（无域名的 VIP 保留、域名留空），一行 = 一条「VIP → 域名 → 内网地址」。
 * 后端 /api/analysis/internet-boundary/ 全量现算 + 内存分页（build_boundary_rows），
 * 一个 VIP 命中多个域名各出一行，多对多靠多行表达、人工去重。
 * 精简口径：只保留 VIP#端口 / 域名 / 内网地址三列（搜索框可搜 VIP / 域名 / 内网地址）。
 */
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useCrudApi } from '@/composables/useCrudApi'
import { getInternetBoundaryRows } from '@/api/asset'
import api from '@/api/index'

const { data, loading, search, page, pageSize, total, fetchData, refetch, pageParams, resetAndFetch } = useCrudApi()

const fetchAll = () => fetchData(() => getInternetBoundaryRows(pageParams()))

watch(search, resetAndFetch)

/**
 * 导出当前搜索条件下的边界大表为 xlsx（列序与页面展示列一致）。
 * 文件由后端 openpyxl 生成，这里只把响应体当 Blob 下载。
 */
const exportLoading = ref(false)
const handleExport = async () => {
  exportLoading.value = true
  try {
    const res = await api.get('/api/analysis/internet-boundary/export/', {
      params: { search: search.value || undefined },
      responseType: 'blob',
      timeout: 300000,
    })
    const url = URL.createObjectURL(res.data as Blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'boundary-relations.xlsx'
    link.click()
    URL.revokeObjectURL(url)
  } catch {
    ElMessage.error('导出失败')
  } finally {
    exportLoading.value = false
  }
}

onMounted(fetchAll)
</script>

<template>
  <PageLayout title="边界可达链路大表">
    <template #actions>
      <el-input v-model="search" placeholder="搜索VIP/域名/内网地址" clearable style="width: 220px" />
      <el-button :loading="exportLoading" @click="handleExport">导出 xlsx</el-button>
      <el-button :loading="loading" @click="refetch">刷新</el-button>
    </template>

    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.internetBoundary" :data="data" :loading="loading">
        <DataColumn prop="vip_target" label="VIP#端口" min-width="180" fixed show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono strong">{{ row.vip_target || row.vip || '-' }}</span>
          </template>
        </DataColumn>
        <DataColumn prop="fqdn" label="域名" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono">{{ row.fqdn || '-' }}</span>
          </template>
        </DataColumn>
        <DataColumn prop="final_target" label="内网地址" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.final_target" class="mono strong">{{ row.final_target }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
      </DataTable>
    </div>
    <DataPagination v-model:page="page" v-model:page-size="pageSize" :total="total" @change="refetch" />
  </PageLayout>
</template>

<style scoped>
.table-wrapper { flex: 1; min-height: 0; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }

.mono { font-family: Menlo, Consolas, monospace; font-size: 12px; }
.strong { font-weight: 600; }
.muted { font-size: 12px; color: var(--el-text-color-secondary); }
</style>
