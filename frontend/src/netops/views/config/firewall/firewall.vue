<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import DataPagination from '@/components/DataPagination.vue'
import FilterBar from '@/components/FilterBar.vue'
import { useCrudApi } from '@/composables/useCrudApi'
import api from '@/api/index'
import type { NatRuleItem } from '@/types'

const { data: natRules, loading, search, page, pageSize, total, fetchData, refetch, pageParams } =
  useCrudApi<NatRuleItem>()
const filterDevice = ref<number | ''>('')

const fetchAll = () =>
  fetchData(() => api.get('/api/configs/nat-rules/', { params: pageParams({ device: filterDevice.value || undefined }) }))

/** 匹配侧是多值展示串数组（为空表示 any），转换侧是单值（为空表示不转换） */
const joinList = (items: string[] | undefined) => (items && items.length ? items.join('、') : 'any')
const orDash = (value: string | undefined) => value || '-'

/** 默认按单台防火墙查看：设备未选时不请求，避免先拉一次全量 */
watch(filterDevice, () => {
  page.value = 1
  if (filterDevice.value) {
    fetchAll()
  } else {
    natRules.value = []
    total.value = 0
  }
})
onMounted(() => {
  if (filterDevice.value) fetchAll()
})
</script>

<template>
  <PageLayout title="NAT 规则">
    <template #actions>
      <FilterBar
        v-model:device="filterDevice"
        v-model:search="search"
        device-type="firewall"
        auto-select
        search-placeholder="搜索规则名称"
      />
    </template>
    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.firewall" :data="natRules" :loading="loading">
        <DataColumn prop="device_hostname" label="设备" width="140" />
        <DataColumn prop="order" label="顺序" width="70" />
        <DataColumn prop="name" label="规则名称" width="160" />
        <DataColumn prop="nat_type" label="类型" width="100">
          <template #default="{ row }">
            <el-tag :type="row.nat_type === 'snat' ? 'primary' : row.nat_type === 'dnat' ? 'warning' : 'danger'" size="small">{{ row.nat_type }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="enabled" label="启用" width="70" align="center">
          <template #default="{ row }">
            <el-tag :type="row.enabled ? 'success' : 'info'" size="small">{{ row.enabled ? '是' : '否' }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="source_addresses_display" label="原源地址" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ joinList(row.source_addresses_display) }}</template>
        </DataColumn>
        <DataColumn prop="destination_addresses_display" label="原目的地址" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ joinList(row.destination_addresses_display) }}</template>
        </DataColumn>
        <DataColumn prop="services_display" label="原服务端口" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">{{ joinList(row.services_display) }}</template>
        </DataColumn>
        <DataColumn prop="translated_source_display" label="转换后源地址" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ orDash(row.translated_source_display) }}</template>
        </DataColumn>
        <DataColumn prop="translated_destination_display" label="转换后目的地址" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ orDash(row.translated_destination_display) }}</template>
        </DataColumn>
        <DataColumn prop="translated_service_display" label="转换后服务端口" min-width="130" show-overflow-tooltip>
          <template #default="{ row }">{{ orDash(row.translated_service_display) }}</template>
        </DataColumn>
        <DataColumn prop="description" label="描述" min-width="150" show-overflow-tooltip />
      </DataTable>
    </div>
    <DataPagination v-model:page="page" v-model:page-size="pageSize" :total="total" @change="refetch" />
  </PageLayout>
</template>

<style scoped>
.table-wrapper { flex: 1; min-height: 0; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
</style>
