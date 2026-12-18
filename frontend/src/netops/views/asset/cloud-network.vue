/**
 * 云资产（/asset/cloud-network）：阿里云 VPC / VSwitch / 路由表的只读缓存。
 *
 * 三张表按页签组织：路由表是本期新增的主体，VPC / VSwitch 作为归属上下文同页可查。
 * 数据全部只读：写入由后端 manage.py sync_aliyun_vpc 负责。
 */
<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import FilterBar from '@/components/FilterBar.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useCrudApi } from '@/composables/useCrudApi'
import { getAliyunVRouterTables, getAliyunVSwitches } from '@/api/asset'
import type { AliyunRouteEntry, AliyunVRouterTable, AliyunVSwitch } from '@/types'

const activeTab = ref<'route-table' | 'vswitch'>('route-table')
const filterType = ref('')

const routeTables = useCrudApi<AliyunVRouterTable>()
const switches = useCrudApi<AliyunVSwitch>()

const fetchRouteTables = () =>
  routeTables.fetchData(() =>
    getAliyunVRouterTables(
      routeTables.pageParams({
        search: routeTables.search.value || undefined,
        route_table_type: filterType.value || undefined,
      }),
    ),
  )

const fetchSwitches = () =>
  switches.fetchData(() =>
    getAliyunVSwitches(switches.pageParams({ search: switches.search.value || undefined })),
  )

const routesOf = (row: Record<string, any>): AliyunRouteEntry[] => row.routes || []

const typeTag = (type: string | null) => (type === 'Custom' ? 'primary' : 'info')
const typeLabel = (type: string | null) => (type === 'Custom' ? '自定义' : type === 'System' ? '系统' : type || '—')

watch(activeTab, (tab) => {
  if (tab === 'route-table') fetchRouteTables()
  else fetchSwitches()
})
watch(filterType, routeTables.resetAndFetch)
watch(routeTables.search, routeTables.resetAndFetch)
watch(switches.search, switches.resetAndFetch)

onMounted(fetchRouteTables)
</script>

<template>
  <PageLayout title="云资产（VPC / VSwitch / 路由表）">
    <template #actions>
      <el-radio-group v-model="activeTab">
        <el-radio-button value="route-table">路由表</el-radio-button>
        <el-radio-button value="vswitch">交换机</el-radio-button>
      </el-radio-group>
    </template>

    <div v-if="activeTab === 'route-table'" class="table-wrapper">
      <FilterBar
        v-model:search="routeTables.search.value"
        :show-device="false"
        search-placeholder="搜索路由表 ID / 名称 / VPC"
        search-width="260px"
      >
        <el-select v-model="filterType" placeholder="路由表类型" clearable style="width: 130px">
          <el-option label="系统" value="System" />
          <el-option label="自定义" value="Custom" />
        </el-select>
      </FilterBar>
      <DataTable :table-key="TABLE_KEYS.cloudVpcRouteTables" :data="routeTables.data.value" :loading="routeTables.loading.value">
        <DataColumn type="expand" label="">
          <template #default="{ row }">
            <div class="panel">
              <div class="panel-title">路由条目（{{ routesOf(row).length }}）</div>
              <el-table :data="routesOf(row)" size="small" class="panel-table">
                <el-table-column prop="destination_cidr_block" label="目标网段" width="180" />
                <el-table-column prop="type" label="条目类型" width="110" />
                <el-table-column prop="next_hop_type" label="下一跳类型" width="130" />
                <el-table-column prop="next_hop_id" label="下一跳 ID" min-width="180" show-overflow-tooltip />
                <el-table-column prop="next_hop_ip" label="下一跳地址" width="150">
                  <template #default="{ row: route }">{{ route.next_hop_ip || '—' }}</template>
                </el-table-column>
                <el-table-column prop="status" label="状态" width="110" />
              </el-table>
              <div class="panel-row"><span class="cell-k">绑定交换机：</span>{{ (row.vswitch_ids || []).join('、') || '—' }}</div>
            </div>
          </template>
        </DataColumn>
        <DataColumn prop="route_table_id" label="路由表 ID" width="210" show-overflow-tooltip />
        <DataColumn prop="route_table_name" label="名称" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ row.route_table_name || '—' }}</template>
        </DataColumn>
        <DataColumn prop="route_table_type" label="类型" width="100">
          <template #default="{ row }">
            <el-tag :type="typeTag(row.route_table_type)" size="small">{{ typeLabel(row.route_table_type) }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="vpc_id" label="VPC" min-width="160" show-overflow-tooltip />
        <DataColumn prop="vrouter_id" label="VRouter" width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ row.vrouter_id || '—' }}</template>
        </DataColumn>
        <DataColumn prop="routes" label="条目数" width="90">
          <template #default="{ row }">{{ routesOf(row).length }}</template>
        </DataColumn>
        <DataColumn prop="creation_time" label="创建时间" width="170">
          <template #default="{ row }">{{ row.creation_time || '—' }}</template>
        </DataColumn>
      </DataTable>
    </div>

    <div v-else class="table-wrapper">
      <FilterBar
        v-model:search="switches.search.value"
        :show-device="false"
        search-placeholder="搜索交换机 ID / 名称 / VPC"
        search-width="260px"
      />
      <DataTable :table-key="TABLE_KEYS.cloudVpcSwitches" :data="switches.data.value" :loading="switches.loading.value">
        <DataColumn prop="vswitch_id" label="交换机 ID" width="210" show-overflow-tooltip />
        <DataColumn prop="vswitch_name" label="名称" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ row.vswitch_name || '—' }}</template>
        </DataColumn>
        <DataColumn prop="vpc_id" label="VPC" min-width="160" show-overflow-tooltip />
        <DataColumn prop="cidr_block" label="网段" width="150" />
        <DataColumn prop="zone_id" label="可用区" width="130" />
        <DataColumn prop="available_ip_address_count" label="可用 IP" width="100">
          <template #default="{ row }">{{ row.available_ip_address_count ?? '—' }}</template>
        </DataColumn>
        <DataColumn prop="status" label="状态" width="100" />
      </DataTable>
    </div>

    <DataPagination
      v-if="activeTab === 'route-table'"
      v-model:page="routeTables.page.value"
      v-model:page-size="routeTables.pageSize.value"
      :total="routeTables.total.value"
      @change="routeTables.refetch"
    />
    <DataPagination
      v-else
      v-model:page="switches.page.value"
      v-model:page-size="switches.pageSize.value"
      :total="switches.total.value"
      @change="switches.refetch"
    />
  </PageLayout>
</template>

<style scoped>
.table-wrapper { flex: 1; min-height: 0; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.panel { padding: 4px 8px 8px; }
.panel-title { font-size: 13px; font-weight: 600; color: var(--el-text-color-primary); margin: 8px 0 6px; }
.panel-table { margin-bottom: 6px; }
.panel-row { font-size: 13px; color: var(--el-text-color-regular); }
.cell-k { color: var(--el-text-color-secondary); }
</style>
