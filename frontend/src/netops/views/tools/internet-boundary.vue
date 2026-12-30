<script setup lang="ts">
/**
 * 互联网资产统计（/tools/internet-boundary）：以设备分组（运行级配置
 * NETOPS_BOUNDARY_GROUP_KEYWORDS，如 生产=INT-BR/INT-LLB、测试=TEST-LLB）边界设备上的
 * 负载均衡 VIP 为基线（排除全零地址），反查域名并三级级联展开：
 * 公网VIP -> 内网LTM VIP -> 内部SLB / 服务器地址端口（全在资产域计算）。
 * 后端 /api/analysis/internet-boundary/ 整表 Redis 缓存 + 内存分页：
 * 无缓存时 GET 自动现算；「统计」按钮 POST 强制重算。
 * 行粒度 = 公网VIP × 域名 × 内网LTM VIP；域名 / 内部SLB / 服务器列是列表。
 */
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useCrudApi } from '@/composables/useCrudApi'
import { getInternetBoundaryRows, recomputeInternetBoundary } from '@/api/asset'
import api from '@/api/index'
import type { InternetBoundaryRow, InternetBoundaryResponse } from '@/types'

const { data, loading, search, page, pageSize, total, fetchData, refetch, pageParams, resetAndFetch } = useCrudApi<InternetBoundaryRow>()

/** 分组（环境名）多选过滤器；选项来自接口返回的 groups（分组配置的键） */
const groups = ref<string[]>([])
const selectedGroups = ref<string[]>([])
/** 上次计算时间（后端整表缓存的时间戳） */
const computedAt = ref('')

const applyPayload = (res: { data?: InternetBoundaryResponse }) => {
  const payload = res?.data
  if (payload) {
    groups.value = payload.groups ?? []
    computedAt.value = payload.computed_at ?? ''
  }
}

const queryParams = () => pageParams({ group: selectedGroups.value.length ? selectedGroups.value : undefined })

const fetchAll = async () => {
  await fetchData(() => getInternetBoundaryRows(queryParams()).then((res) => (applyPayload(res), res)))
}

/** 统计按钮：POST 强制重算整表并回写缓存，完成后按当前条件重新展示 */
const recomputing = ref(false)
const handleRecompute = async () => {
  recomputing.value = true
  try {
    await recomputeInternetBoundary(queryParams()).then((res) => (applyPayload(res), res))
    await refetch()
    ElMessage.success('统计完成')
  } catch (e: any) {
    ElMessage.error(e?.code === 'ECONNABORTED' ? '统计超时，请稍后重试' : '统计失败')
  } finally {
    recomputing.value = false
  }
}

watch(search, resetAndFetch)
watch(selectedGroups, resetAndFetch)

/**
 * 导出当前过滤条件下的统计表为 xlsx（列序与页面展示列一致）。
 * 文件由后端 openpyxl 生成，这里只把响应体当 Blob 下载。
 */
const exportLoading = ref(false)
const handleExport = async () => {
  exportLoading.value = true
  try {
    const res = await api.get('/api/analysis/internet-boundary/export/', {
      params: { group: selectedGroups.value.length ? selectedGroups.value : undefined, search: search.value || undefined },
      responseType: 'blob',
      timeout: 300000,
    })
    const url = URL.createObjectURL(res.data as Blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `internet-asset-stats-${new Date().toISOString().slice(0, 10)}.xlsx`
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
  <PageLayout title="互联网资产统计">
    <template #actions>
      <el-select v-model="selectedGroups" multiple collapse-tags clearable placeholder="环境（全部）" style="width: 200px">
        <el-option v-for="name in groups" :key="name" :label="name" :value="name" />
      </el-select>
      <el-input v-model="search" placeholder="搜索公网地址/域名/内网地址" clearable style="width: 240px" />
      <span v-if="computedAt" class="computed-at">上次统计：{{ computedAt }}</span>
      <el-button type="primary" :loading="recomputing" @click="handleRecompute">统计</el-button>
      <el-button :loading="exportLoading" @click="handleExport">导出 xlsx</el-button>
      <el-button :loading="loading" @click="refetch">刷新</el-button>
    </template>

    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.internetBoundary" :data="data" :loading="loading">
        <DataColumn prop="group" label="环境" width="90" fixed>
          <template #default="{ row }">
            <el-tag size="small" :type="row.group === '生产' ? 'success' : 'warning'">{{ row.group || '-' }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="fqdns" label="域名" min-width="220" fixed>
          <template #default="{ row }">
            <template v-if="row.fqdns?.length">
              <el-tag v-for="fqdn in row.fqdns" :key="fqdn" size="small" type="info" class="tag-gap">{{ fqdn }}</el-tag>
            </template>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="vip_vs_ports" label="域名VS端口" min-width="110">
          <template #default="{ row }">
            <template v-if="row.vip_vs_ports?.length">
              <el-tag v-for="port in row.vip_vs_ports" :key="port" size="small" class="tag-gap mono-tag">{{ port }}</el-tag>
            </template>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="vip_target" label="公网地址端口" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono strong">{{ row.vip_target || '-' }}</span>
          </template>
        </DataColumn>
        <DataColumn prop="inner_vip" label="内网LTM VIP" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.inner_vip" class="mono strong">{{ row.inner_vip }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="slb_targets" label="内部SLB" min-width="150">
          <template #default="{ row }">
            <template v-if="row.slb_targets?.length">
              <el-tag v-for="target in row.slb_targets" :key="target" size="small" class="tag-gap mono-tag">{{ target }}</el-tag>
            </template>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="server_targets" label="服务器地址端口" min-width="220">
          <template #default="{ row }">
            <template v-if="row.server_targets?.length">
              <el-tag v-for="target in row.server_targets" :key="target" size="small" type="info" class="tag-gap mono-tag">{{ target }}</el-tag>
            </template>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="external_targets" label="外部地址端口" min-width="200">
          <template #default="{ row }">
            <template v-if="row.external_targets?.length">
              <el-tag v-for="target in row.external_targets" :key="target" size="small" type="warning" class="tag-gap mono-tag">{{ target }}</el-tag>
            </template>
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

.computed-at { font-size: 12px; color: var(--el-text-color-secondary); }

.mono { font-family: Menlo, Consolas, monospace; font-size: 12px; }
.strong { font-weight: 600; }
.muted { font-size: 12px; color: var(--el-text-color-secondary); }
.tag-gap { margin-right: 4px; }
.mono-tag { font-family: Menlo, Consolas, monospace; }
</style>
