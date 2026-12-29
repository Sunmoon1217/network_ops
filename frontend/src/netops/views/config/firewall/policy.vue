<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import DataPagination from '@/components/DataPagination.vue'
import FilterBar from '@/components/FilterBar.vue'
import AccessFlowPanel from './AccessFlowPanel.vue'
import { useCrudApi } from '@/composables/useCrudApi'
import api from '@/api/index'
import type { AccessFlowPolicyFilter, PolicyItem } from '@/types'

const {
  data: policies,
  loading,
  search,
  page,
  pageSize,
  total,
  fetchData,
  refetch,
  pageParams,
} = useCrudApi<PolicyItem>()
const filterDevice = ref<number | ''>('')
const filterSrc = ref('')
const filterDst = ref('')
const filterService = ref('')
/** 访问流专属的动作筛选（统一过滤器插槽里仅访问流页签显示） */
const filterAction = ref<'' | 'allow' | 'deny'>('')

/**
 * 页内标签页：策略列表（管理视角，一条策略一行）/ 访问流（审计视角，展开后的
 * 业务流一行）——同一份策略数据的两种粒度，不进导航、并列互达。
 */
const activeTab = ref<'policy' | 'flows'>('policy')

/** 从策略行「展开」带来的访问流过滤条件（id 是 Policy 主键，对接 ?policy=） */
const flowPolicy = ref<AccessFlowPolicyFilter | null>(null)

/** 访问策略按单台设备查看：设备未选时不请求，避免先拉一次全量 */
const fetchAll = () =>
  fetchData(() =>
    api.get('/api/configs/policies/', {
      params: pageParams({
        device: filterDevice.value,
        src: filterSrc.value || undefined,
        dst: filterDst.value || undefined,
        service: filterService.value || undefined,
      }),
    })
  )

/** 策略行 → 访问流标签页，并按该策略过滤命中的访问流 */
const openFlows = (id: number, name: string, policyId: string) => {
  flowPolicy.value = { id, label: name || policyId }
  activeTab.value = 'flows'
}

const actionLabel = (action: string) => (action === 'allow' ? '允许' : '拒绝')
/** 后端已格式化成字符串数组，这里只负责拼接展示（地址簿引用形如 `office(10.0.0.0/24)`） */
const joinList = (items: string[] | undefined) => (items && items.length ? items.join('、') : 'any')

watch([filterDevice, filterSrc, filterDst, filterService], () => {
  page.value = 1
  if (filterDevice.value) {
    fetchAll()
  } else {
    policies.value = []
    total.value = 0
  }
})
onMounted(() => {
  if (filterDevice.value) fetchAll()
})
</script>

<template>
  <PageLayout title="访问策略">
    <div class="content">
      <!-- 统一过滤器：策略列表与访问流共用；设备 / 源地址 / 目的地址 / 服务端口 分开过滤（后三个是自由文本搜索） -->
      <div class="filter-bar">
        <FilterBar
          v-model:device="filterDevice"
          v-model:search="search"
          device-type="firewall"
          auto-select
          search-placeholder="搜索名称/ID/IP/端口"
          search-width="180px"
        >
          <el-input v-model="filterSrc" placeholder="搜索源地址" clearable style="width: 150px" />
          <el-input v-model="filterDst" placeholder="搜索目的地址" clearable style="width: 150px" />
          <el-input v-model="filterService" placeholder="搜索服务/端口" clearable style="width: 150px" />
          <el-select v-if="activeTab === 'flows'" v-model="filterAction" clearable placeholder="动作" style="width: 104px">
            <el-option label="允许" value="allow" />
            <el-option label="拒绝" value="deny" />
          </el-select>
          <el-tag v-if="activeTab === 'flows' && flowPolicy" type="warning" closable @close="flowPolicy = null">
            策略: {{ flowPolicy.label }}
          </el-tag>
        </FilterBar>
      </div>
      <div class="tabs-bar">
        <el-tabs v-model="activeTab">
          <el-tab-pane label="策略列表" name="policy" />
          <el-tab-pane label="访问流" name="flows" />
        </el-tabs>
      </div>

      <template v-if="activeTab === 'policy'">
        <div class="table-wrapper">
          <DataTable :table-key="TABLE_KEYS.firewallPolicy" :data="policies" :loading="loading">
            <DataColumn prop="policy_id" label="策略ID" width="100" />
            <DataColumn prop="name" label="策略名称" width="150" show-overflow-tooltip />
            <DataColumn prop="action" label="动作" width="80" align="center">
              <template #default="{ row }">
                <el-tag :type="row.action === 'allow' ? 'success' : 'danger'" size="small">
                  {{ actionLabel(row.action) }}
                </el-tag>
              </template>
            </DataColumn>
            <DataColumn prop="source_addresses_display" label="源地址" min-width="160" show-overflow-tooltip>
              <template #default="{ row }">{{ joinList(row.source_addresses_display) }}</template>
            </DataColumn>
            <DataColumn prop="destination_addresses_display" label="目的地址" min-width="160" show-overflow-tooltip>
              <template #default="{ row }">{{ joinList(row.destination_addresses_display) }}</template>
            </DataColumn>
            <DataColumn prop="services_display" label="端口" min-width="130" show-overflow-tooltip>
              <template #default="{ row }">{{ joinList(row.services_display) }}</template>
            </DataColumn>
            <DataColumn prop="enabled" label="状态" width="80" align="center">
              <template #default="{ row }">
                <el-tag :type="row.enabled ? 'success' : 'info'" size="small">{{ row.enabled ? '启用' : '停用' }}</el-tag>
              </template>
            </DataColumn>
            <DataColumn prop="log" label="日志" width="70" align="center">
              <template #default="{ row }">
                <el-tag :type="row.log ? 'warning' : 'info'" size="small">{{ row.log ? '开' : '关' }}</el-tag>
              </template>
            </DataColumn>
            <DataColumn label="操作" width="80" align="center" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" @click="openFlows(row.id, row.name, row.policy_id)">展开</el-button>
              </template>
            </DataColumn>
          </DataTable>
        </div>
        <DataPagination v-model:page="page" v-model:page-size="pageSize" :total="total" @change="refetch" />
      </template>

      <AccessFlowPanel
        v-else
        :policy-filter="flowPolicy"
        :device="filterDevice"
        :src="filterSrc"
        :dst="filterDst"
        :service="filterService"
        :search="search"
        :action="filterAction"
      />
    </div>
  </PageLayout>
</template>

<style scoped>
.content {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--el-bg-color);
  border-radius: 8px;
  overflow: hidden;
}
.filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 8px 16px;
  flex-shrink: 0;
}
.tabs-bar {
  flex-shrink: 0;
  padding: 0 16px;
}
.tabs-bar :deep(.el-tabs__header) {
  margin-bottom: 8px;
}
.table-wrapper {
  flex: 1;
  min-height: 0;
}
</style>
