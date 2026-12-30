<script setup lang="ts">
/**
 * 边界可达链路大表（/tools/internet-boundary）：以边界设备（Device.hostname 命中 BR / LLB）
 * 上的非全零 VIP 为基准，反查关联域名并展开 LTM 链路，一行 = 一条「VIP → 域名 → 链路」。
 * 后端 /api/analysis/internet-boundary/ 全量现算 + 内存分页（build_boundary_rows），
 * 一个 VIP 命中多个域名各出一行（`vip_fqdn_count` 标注命中域名数），多对多靠多行表达、
 * 人工去重。链路列复用软资产大表口径（见 internet-asset-soft.vue），前面多一段 VIP 列。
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

/** 链路行状态标签：解析成功不带标签，断链 / 提示按内容归类 */
const noteTag = (note: string | undefined): { type: 'success' | 'danger' | 'warning' | 'info'; text: string } | null => {
  if (!note) return null
  if (note.includes('GTM 虚拟服务器未找到')) return { type: 'danger', text: 'GTM VS 未找到' }
  if (note.includes('无对应 LTM 虚拟服务器')) return { type: 'warning', text: '无对应 LTM VS' }
  if (note.includes('未找到')) return { type: 'danger', text: note }
  return { type: 'info', text: note }
}

// —— 列配置：普通文本列走 v-for 统一渲染（空值显示 -，list 列数组顿号连接） ——

interface SoftColumn {
  prop: string
  label: string
  minWidth: number
  mono?: boolean
  list?: boolean
}

const cellText = (row: Record<string, any>, col: SoftColumn): string => {
  const value = row[col.prop]
  if (col.list) return Array.isArray(value) ? value.filter(Boolean).join('、') : ''
  return value === null || value === undefined ? '' : String(value)
}

const boolText = (value: boolean | null | undefined): string => (value === null || value === undefined ? '' : value ? '启用' : '停用')

const finalTypeText: Record<string, string> = { server: '真实服务器', vs: '中间 VS', gtm_vip: 'GTM VIP' }
const ownerStatusText: Record<string, string> = { enabled: '启用', disabled: '停用' }

/** VIP 段之后、池之前的域名算法列 */
const domainColumns: SoftColumn[] = [
  { prop: 'wideip_lb_mode', label: 'WideIP算法', minWidth: 90 },
  { prop: 'pool_order', label: '池Order', minWidth: 70 },
  { prop: 'pool_ratio', label: '池Ratio', minWidth: 70 },
]

const gtmColumns: SoftColumn[] = [
  { prop: 'pool_lb_mode', label: '池算法', minWidth: 90 },
  { prop: 'pool_alternate_mode', label: '池备选', minWidth: 90 },
  { prop: 'pool_fallback_mode', label: '池回退', minWidth: 90 },
  { prop: 'pool_fallback_ip', label: '回退IP', minWidth: 110, mono: true },
  { prop: 'pool_ttl', label: '池TTL', minWidth: 60 },
  { prop: 'pool_monitors', label: '池监控', minWidth: 100, list: true },
  { prop: 'member_order', label: '成员Order', minWidth: 80 },
  { prop: 'member_ratio', label: '成员Ratio', minWidth: 80 },
  { prop: 'member_status', label: '成员状态', minWidth: 80 },
  { prop: 'member_monitor', label: '成员监控', minWidth: 100 },
  { prop: 'gtm_server', label: 'GTM Server', minWidth: 110 },
  { prop: 'gtm_datacenter', label: '数据中心', minWidth: 90 },
  { prop: 'gtm_server_monitor', label: 'Server监控', minWidth: 100 },
  { prop: 'gtm_server_type', label: 'Server类型', minWidth: 90 },
  { prop: 'gtm_target', label: 'GTM VIP', minWidth: 130, mono: true },
  { prop: 'gtm_vs_monitor', label: 'GTM VS监控', minWidth: 100 },
]

/** LTM 三级同构列（l1=LLB / l2=SLB / l3=三级级联），每级同一段列 + 级联标记 */
const levelColumns: SoftColumn[] = [
  { prop: 'name', label: 'VS名', minWidth: 120 },
  { prop: 'target', label: 'VS地址#端口', minWidth: 130, mono: true },
  { prop: 'protocol', label: '协议', minWidth: 60 },
  { prop: 'status', label: 'VS状态', minWidth: 70 },
  { prop: 'source', label: '源地址', minWidth: 90, mono: true },
  { prop: 'persist', label: '会话保持', minWidth: 100 },
  { prop: 'profiles', label: 'Profile', minWidth: 120, list: true },
  { prop: 'rules', label: 'iRule', minWidth: 120, list: true },
  { prop: 'pool_name', label: '池名', minWidth: 120 },
  { prop: 'pool_mode', label: '池算法', minWidth: 90 },
  { prop: 'pool_monitors', label: '池监控', minWidth: 100, list: true },
  { prop: 'member_name', label: '成员名', minWidth: 110 },
  { prop: 'member_target', label: '成员地址#端口', minWidth: 130, mono: true },
]
const levels = ['l1', 'l2', 'l3'] as const
const levelLabels: Record<(typeof levels)[number], string> = { l1: '一级', l2: '二级', l3: '三级' }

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
        <DataColumn prop="vip" label="边界VIP" min-width="180" fixed show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono strong">{{ row.vip_target || row.vip || '-' }}</span>
            <el-tag v-if="row.vip_fqdn_count > 1" size="small" type="warning" class="tag-gap">{{ row.vip_fqdn_count }} 域名</el-tag>
            <el-tag v-if="scopeText(row.asset_scope)" size="small" :type="row.asset_scope === 'external' ? 'warning' : 'success'" class="tag-gap">
              {{ scopeText(row.asset_scope) }}
            </el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="boundary_devices" label="边界设备" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.boundary_devices">{{ row.boundary_devices }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>

        <DataColumn prop="wideip" label="域名" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono">{{ row.wideip || '-' }}</span>
            <el-tag v-if="row.rtype" size="small" type="info" class="tag-gap">{{ row.rtype }}</el-tag>
          </template>
        </DataColumn>

        <DataColumn v-for="col in domainColumns" :key="col.prop" :prop="col.prop" :label="col.label" :min-width="col.minWidth" show-overflow-tooltip>
          <template #default="{ row }">
            <span :class="{ mono: col.mono }">{{ cellText(row, col) || '-' }}</span>
          </template>
        </DataColumn>

        <DataColumn prop="pool_name" label="池名" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.pool_name">{{ row.pool_name }}</span>
            <span v-else class="muted">-</span>
            <el-tag v-if="row.pool_found === false" size="small" type="danger" class="tag-gap">池缺失</el-tag>
          </template>
        </DataColumn>

        <DataColumn v-for="col in gtmColumns" :key="col.prop" :prop="col.prop" :label="col.label" :min-width="col.minWidth" show-overflow-tooltip>
          <template #default="{ row }">
            <span :class="{ mono: col.mono }">{{ cellText(row, col) || '-' }}</span>
          </template>
        </DataColumn>

        <DataColumn prop="gtm_vs_name" label="GTM VS" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.gtm_vs_name">{{ row.gtm_vs_name }}</span>
            <span v-else class="muted">-</span>
            <el-tag v-if="row.gtm_vs_found === false" size="small" type="danger" class="tag-gap">未找到</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="gtm_vs_enabled" label="GTM VS启用" min-width="90">
          <template #default="{ row }">
            <span v-if="boolText(row.gtm_vs_enabled)">{{ boolText(row.gtm_vs_enabled) }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>

        <template v-for="level in levels" :key="level">
          <DataColumn
            v-for="col in levelColumns"
            :key="`${level}_${col.prop}`"
            :prop="`${level}_${col.prop}`"
            :label="`${levelLabels[level]}·${col.label}`"
            :min-width="col.minWidth"
            show-overflow-tooltip
          >
            <template #default="{ row }">
              <span :class="{ mono: col.mono }">{{ cellText(row, { ...col, prop: `${level}_${col.prop}` }) || '-' }}</span>
            </template>
          </DataColumn>
          <DataColumn :prop="`${level}_matched`" :label="`${levelLabels[level]}·级联`" min-width="70">
            <template #default="{ row }">
              <el-tag v-if="row[`${level}_matched`]" size="small" type="success">已级联</el-tag>
              <span v-else class="muted">-</span>
            </template>
          </DataColumn>
        </template>

        <DataColumn prop="final_target" label="终点地址#端口" min-width="150" show-overflow-tooltip>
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
        <DataColumn prop="owner" label="负责人" min-width="100">
          <template #default="{ row }">
            <span v-if="row.owner">{{ row.owner }}</span>
            <span v-else class="muted">-</span>
            <el-tag v-if="row.owner_status === 'disabled'" size="small" type="warning" class="tag-gap">停用</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="owner_status" label="负责人状态" min-width="90">
          <template #default="{ row }">
            <span v-if="ownerStatusText[row.owner_status]">{{ ownerStatusText[row.owner_status] }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="owner_hostname" label="负责人主机名" min-width="110" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.owner_hostname">{{ row.owner_hostname }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="final_ip" label="匹配IP" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.final_ip" class="mono">{{ row.final_ip }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="depth" label="链路级数" min-width="80">
          <template #default="{ row }">
            <span v-if="row.depth">{{ row.depth }}级LTM</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="note" label="说明" min-width="130" show-overflow-tooltip>
          <template #default="{ row }">
            <el-tag v-if="noteTag(row.note)" :type="noteTag(row.note)!.type" size="small">{{ noteTag(row.note)!.text }}</el-tag>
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
