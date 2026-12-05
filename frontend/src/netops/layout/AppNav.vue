<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useLayoutStore } from '@netops/stores/layout'
import { IconLayoutSide } from '@/assets/menu-icons'
import type { MenuItem } from '@/types'
import { menuOptions, findTopGroup, findSecondGroup, firstPath } from '@netops/layout/menu'

const route = useRoute()
const layoutStore = useLayoutStore()
const collapsed = computed(() => layoutStore.collapsed)

// 当前路由归属的一级 / 二级。折叠型一级（flat）侧栏只画单项，两个三级页都高亮它本身；
// 其余：二级组（自己还有三级）用组 key 高亮，一级叶子与二级叶子用路由路径。
const activeIndex = computed(() => {
  const top = findTopGroup(route.path)
  if (top?.flat) return top.index
  const second = findSecondGroup(route.path, top)
  if (second?.children?.length) return second.index
  return second?.index ?? top?.index ?? route.path
})

// 二级项点击目标：二级组去它的第一个三级叶子，二级叶子就是自己
const targetOf = (item: MenuItem) => (item.children?.length ? (firstPath(item) ?? item.index) : item.index)
</script>

<template>
  <div class="app-nav">
    <div class="nav-logo">
      <span v-if="!collapsed" class="logo-text"><strong>Network Ops</strong></span>
      <span v-else class="logo-icon"><strong>N</strong></span>
    </div>

    <el-menu
      mode="vertical"
      :default-active="activeIndex"
      :collapse="collapsed"
      :unique-opened="true"
      class="app-menu"
    >
      <template v-for="item in menuOptions" :key="item.index">
        <!-- 一级叶子，或折叠型一级（flat）：侧栏单项直达，三级页在顶栏（SubMenuBar） -->
        <el-menu-item v-if="!item.children?.length || item.flat" :index="item.index" class="nav-item">
          <el-icon><component :is="item.icon?.()?.children?.default" /></el-icon>
          <template #title><span>{{ item.label }}</span></template>
          <router-link :to="firstPath(item) ?? item.index" class="nav-link-overlay" :aria-label="item.label" />
        </el-menu-item>

        <!-- 一级分组：展开后是一级下的二级菜单；三级菜单在顶栏（SubMenuBar） -->
        <el-sub-menu v-else :index="item.index">
          <template #title>
            <el-icon><component :is="item.icon?.()?.children?.default" /></el-icon>
            <span>{{ item.label }}</span>
          </template>
          <el-menu-item
            v-for="second in item.children"
            :key="second.index"
            :index="second.index"
            class="nav-item"
          >
            <template #title><span>{{ second.label }}</span></template>
            <router-link :to="targetOf(second)" class="nav-link-overlay" :aria-label="second.label" />
          </el-menu-item>
        </el-sub-menu>
      </template>
    </el-menu>

    <div class="nav-collapse" @click="layoutStore.toggleCollapsed">
      <el-icon :class="{ collapsed }" :size="18"><component :is="IconLayoutSide" /></el-icon>
    </div>
  </div>
</template>

<style scoped>
.app-nav {
  /* 导航本体两个主题都是深色块（Django admin / Zabbix 那种），所以文字统一白色，
     只让色相与深浅随主题变；下面的规则只用这几个变量。 */
  --nav-fg: var(--el-color-white);
  --nav-hover-bg: color-mix(in srgb, var(--el-color-white) 12%, transparent);
  --nav-active-bg: color-mix(in srgb, var(--el-color-white) 10%, transparent);
  --nav-accent: var(--el-color-primary-light-5);
  --nav-accent-hover-bg: color-mix(in srgb, var(--el-color-primary) 18%, transparent);
  --nav-accent-active-bg: color-mix(in srgb, var(--el-color-primary) 24%, transparent);
  --nav-divider: color-mix(in srgb, var(--el-color-white) 14%, transparent);
  --nav-muted: color-mix(in srgb, var(--el-color-white) 65%, transparent);
  /* el-menu 默认会铺自己的底色和 hover 底色，这里全部交给侧栏本体 */
  --el-menu-bg-color: transparent;
  --el-menu-hover-bg-color: transparent;
  --el-menu-text-color: var(--nav-fg);
  --el-menu-active-color: var(--nav-fg);
  position: relative;
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 0;
}
/* 暗色本体更黑，二级菜单可以回到更饱和的主题色 */
html.dark .app-nav {
  --nav-accent: var(--el-color-primary-light-3);
}
.app-nav :deep(.el-menu) {
  width: 100%;
  flex: 1;
  border-right: none;
}
/* 一级菜单：完全透明，直接露出导航本体，只靠文字色区分；hover / 选中才浮一层底 */
.app-nav :deep(.app-menu > .el-menu-item),
.app-nav :deep(.app-menu > .el-sub-menu > .el-sub-menu__title) {
  background: transparent;
  color: var(--nav-fg);
}
.app-nav :deep(.app-menu > .el-menu-item .el-icon),
.app-nav :deep(.app-menu > .el-sub-menu > .el-sub-menu__title .el-icon) {
  color: var(--nav-fg);
}
.app-nav :deep(.app-menu > .el-menu-item:hover),
.app-nav :deep(.app-menu > .el-sub-menu > .el-sub-menu__title:hover) {
  background: var(--nav-hover-bg);
}
.app-nav :deep(.app-menu > .el-menu-item.is-active),
.app-nav :deep(.app-menu > .el-sub-menu.is-active > .el-sub-menu__title) {
  background: var(--nav-active-bg);
  color: var(--nav-fg);
}
/* 二级菜单：主题色文字，hover / 选中用主题色的半透明底 */
.app-nav :deep(.app-menu > .el-sub-menu > .el-menu > .el-menu-item) {
  color: var(--nav-accent);
}
.app-nav :deep(.app-menu > .el-sub-menu > .el-menu > .el-menu-item:hover) {
  background: var(--nav-accent-hover-bg);
  color: var(--nav-accent);
}
.app-nav :deep(.app-menu > .el-sub-menu > .el-menu > .el-menu-item.is-active) {
  background: var(--nav-accent-active-bg);
  color: var(--nav-accent);
}
/* 整个菜单项都是 <a>：中键新开 / 右键复制链接都可用，且不影响折叠时的图标 + tooltip */
.app-nav :deep(.nav-item) { position: relative; }
.app-nav :deep(.nav-link-overlay) {
  position: absolute;
  inset: 0;
  z-index: 1;
}
.nav-logo {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 42px;
  border-bottom: 1px solid var(--nav-divider);
  flex-shrink: 0;
}
.logo-text { font-size: 1rem; font-weight: 600; color: var(--nav-fg); }
.logo-icon { font-size: 1.2rem; color: var(--nav-accent); }
.nav-collapse {
  position: absolute;
  bottom: 0;
  left: 0;
  width: 64px;
  display: flex;
  align-items: center;
  justify-content: center;
  height: 36px;
  border-top: 1px solid var(--nav-divider);
  cursor: pointer;
  color: var(--nav-muted);
}
.nav-collapse:hover { background: var(--nav-hover-bg); }
.nav-collapse .collapsed { transform: rotate(180deg); }
</style>
