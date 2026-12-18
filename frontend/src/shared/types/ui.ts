/** 侧边导航菜单项（递归结构） */
export interface MenuItem {
    index: string
    label: string
    icon?: () => any
    children?: MenuItem[]
    /** 折叠型一级分组：侧栏不展开子菜单、整体渲染成单项直达第一个叶子；三级仍由左上角 SubMenuBar 承载 */
    flat?: boolean
}

/** 统计卡片视图模型：level 决定异常计数的配色 */
export interface StatCard {
    label: string
    value: number
    hint: string
    level: 'normal' | 'warning' | 'danger'
}
