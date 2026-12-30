<script setup lang="ts">
/**
 * 边界可达链路大表（/tools/internet-boundary）：以边界设备（Device.hostname 命中 BR / LLB）
 * 上的非全零 VIP 为基准，反查关联域名并展开 LTM 链路，一行 = 一条「VIP → 域名 → 内网终点」。
 * 后端 /api/analysis/internet-boundary/ 全量现算 + 内存分页（build_boundary_rows），
 * 一个 VIP 命中多个域名各出一行（`vip_fqdn_count` 标注命中域名数），多对多靠多行表达、
 * 人工去重。精简口径：只保留边界 VIP / 域名 / VIP 对应的内网终点，其余软资产大表列先去掉。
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

/** 内外网维度切换：all 不过滤（接口不传 scope） */
const scopeFilter = ref<'all' | 'internal' | 'external'>('all')
/** 边界设备主机名关键字过滤（作用于 VIP 归属设备） */
const boundaryDevice = ref('')

const fetchAll = () =>
  fetchData(() =>
    getInternetBoundaryRows(
      pageParams({
        scope: scopeFilter.value === 'all' ? undefined : scopeFilter.value,
        boundary_device: boundaryDevice.value || undefined,
      }),
    ),
  )

watch(scopeFilter, resetAndFetch)
watch(boundaryDevice, resetAndFetch)

/** 资产内外网取值 → 显示文案 */
const scopeText = (scope: string | undefined): string => (scope === 'external' ? '外网' : scope === 'internal' ? '内网' : '')

/** 终点类型取值 → 显示文案 */
const finalTypeText: Record<string, string> = { server: '真实服务器', vs: '中间 VS', gtm_vip: 'GTM VIP' }

/**
 * 导出当前过滤条件下的边界大表为 xlsx（列序与页面展示列一致）。
 * 文件由后端 openpyxl 生成，这里只把响应体当 Blob 下载；过滤参数与列表一致。
 */
const exportLoading = ref(false)
const handleExport = async () => {
  exportLoading.value = true
  try {
    const res = await api.get('/api/analysis/internet-boundary/export/', {
      params: {
        search: search.value || undefined,
        scope: scopeFilter.value === 'all' ? undefined : scopeFilter.value,
        boundary_device: boundaryDevice.value || undefined,
      },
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
      <el-radio-group v-model="scopeFilter">
        <el-radio-button value="all">全部</el-radio-button>
        <el-radio-button value="internal">内网</el-radio-button>
        <el-radio-button value="external">外网</el-radio-button>
      </el-radio-group>
      <el-input v-model="boundaryDevice" placeholder="边界设备" clearable style="width: 150px" />
      <el-input v-model="search" placeholder="搜索域名/VIP" clearable style="width: 200px" />
      <el-button :loading="exportLoading" @click="handleExport">导出 xlsx</el-button>
      <el-button :loading="loading" @click="refetch">刷新</el-button>
    </template>

    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.internetBoundary" :data="data" :loading="loading">
        <DataColumn prop="boundary_devices" label="边界设备" min-width="140" fixed show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.boundary_devices">{{ row.boundary_devices }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="vip" label="边界VIP" min-width="180" fixed show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono strong">{{ row.vip_target || row.vip || '-' }}</span>
            <el-tag v-if="row.vip_fqdn_count > 1" size="small" type="warning" class="tag-gap">{{ row.vip_fqdn_count }} 域名</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="fqdn" label="域名" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono">{{ row.fqdn || '-' }}</span>
          </template>
        </DataColumn>
        <DataColumn prop="asset_scope" label="内外网" min-width="80">
          <template #default="{ row }">
            <el-tag v-if="scopeText(row.asset_scope)" size="small" :type="row.asset_scope === 'external' ? 'warning' : 'success'">
              {{ scopeText(row.asset_scope) }}
            </el-tag>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="final_target" label="内网地址" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.final_target" class="mono strong">{{ row.final_target }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="final_type" label="终点类型" min-width="90">
          <template #default="{ row }">
            <span v-if="finalTypeText[row.final_type]">{{ finalTypeText[row.final_type] }}</span>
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
.tag-gap { margin-left: 4px; }
</style>
