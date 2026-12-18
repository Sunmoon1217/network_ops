import { defineStore } from 'pinia'
import { ref } from 'vue'

// ---------------------------------------------------------------------------
// 调色板（主题变量唯一源头，全部经 applyTheme 写到 documentElement 的内联样式上）
// 亮色：同品牌色相的加深青蓝主色 + 冷调中性色；暗色：品牌亮青 + 深海军蓝（与大屏同族）。
// ---------------------------------------------------------------------------

/** 品牌青色（大屏 stylevar --blue 同源），暗色主题主色 */
const PRIMARY_DARK = '#34c8ff'
/** 亮色主题主色：同色相加深，保证主色按钮白字 / 链接文字可读 */
const PRIMARY_LIGHT = '#0894c8'
/** 暗色模式下亮青主色填充上的文字 / 图形颜色，深海军蓝 */
const ON_PRIMARY_DARK = '#041f2e'

// Element Plus 色阶算法：light-N = N*10% 底色 + (1-N/10) 主色（亮色底=白、暗色底=暗面底色），
// dark-2 = 20% 黑（亮色）/ 暗面底色（暗色）+ 80% 主色。标签、朴素按钮、告警底色都取这些阶。
const mix = (a: string, b: string, weightOfA: number): string => {
  const toRgb = (hex: string): [number, number, number] => [
    parseInt(hex.slice(1, 3), 16), parseInt(hex.slice(3, 5), 16), parseInt(hex.slice(5, 7), 16),
  ]
  const [r1, g1, b1] = toRgb(a)
  const [r2, g2, b2] = toRgb(b)
  const w = Math.min(Math.max(weightOfA, 0), 1)
  const ch = (x: number, y: number) => Math.round(x * w + y * (1 - w)).toString(16).padStart(2, '0')
  return `#${ch(r1, r2)}${ch(g1, g2)}${ch(b1, b2)}`
}

type Scale = { light3: string, light5: string, light7: string, light8: string, light9: string, dark2: string }

const scaleOf = (color: string, tintBase: string, darkBase: string): Scale => ({
  light3: mix(color, tintBase, 0.7),
  light5: mix(color, tintBase, 0.5),
  light7: mix(color, tintBase, 0.3),
  light8: mix(color, tintBase, 0.2),
  light9: mix(color, tintBase, 0.1),
  dark2: mix(color, darkBase, 0.8),
})

/** 状态色（success / warning / danger / info），与主色一起生成完整色阶（error 复用 danger） */
const STATUS_LIGHT = { success: '#18a058', warning: '#e6a23c', danger: '#d03050', info: '#86909c' }
const STATUS_DARK = { success: '#3ecf8e', warning: '#f2b544', danger: '#ff6c84', info: '#93a1b5' }

// 中性色：亮色冷灰、暗色海军蓝，同一色相家族
const NEUTRAL_LIGHT: Record<string, string> = {
  '--el-text-color-primary': '#1d2b3a',
  '--el-text-color-regular': '#46566d',
  '--el-text-color-secondary': '#7f8ea3',
  '--el-text-color-placeholder': '#a8b5c6',
  '--el-text-color-disabled': '#c5d0de',
  '--el-bg-color': '#ffffff',
  '--el-bg-color-page': '#f2f5f9',
  '--el-bg-color-overlay': '#ffffff',
  '--el-border-color': '#d6dfe9',
  '--el-border-color-light': '#dfe7ee',
  '--el-border-color-lighter': '#e8eef4',
  '--el-border-color-extra-light': '#f0f5f9',
  '--el-border-color-dark': '#ccd6e2',
  '--el-border-color-darker': '#c0cddc',
  '--el-fill-color': '#eef2f7',
  '--el-fill-color-light': '#f2f6fa',
  '--el-fill-color-lighter': '#f6f9fc',
  '--el-fill-color-extra-light': '#fafcfe',
  '--el-fill-color-dark': '#e8edf3',
  '--el-fill-color-darker': '#e1e8ef',
  '--el-fill-color-blank': '#ffffff',
  '--el-box-shadow': '0 12px 32px 4px rgba(21, 44, 74, 0.08), 0 8px 20px rgba(21, 44, 74, 0.07)',
  '--el-box-shadow-light': '0 4px 12px rgba(21, 44, 74, 0.10)',
  '--el-box-shadow-lighter': '0 2px 8px rgba(21, 44, 74, 0.09)',
  '--el-box-shadow-dark': '0 16px 48px 16px rgba(21, 44, 74, 0.09), 0 12px 32px rgba(21, 44, 74, 0.10)',
  '--el-mask-color': 'rgba(21, 44, 74, 0.5)',
  '--el-mask-color-extra-light': 'rgba(21, 44, 74, 0.12)',
  '--netops-on-primary': '#ffffff',
}

const NEUTRAL_DARK: Record<string, string> = {
  '--el-text-color-primary': '#e8eef7',
  '--el-text-color-regular': '#c7d2e2',
  '--el-text-color-secondary': '#92a2ba',
  '--el-text-color-placeholder': '#6f8198',
  '--el-text-color-disabled': '#52647e',
  '--el-bg-color': '#0f1829',
  '--el-bg-color-page': '#0a101d',
  '--el-bg-color-overlay': '#141f33',
  '--el-border-color': '#2e4059',
  '--el-border-color-light': '#273751',
  '--el-border-color-lighter': '#212d45',
  '--el-border-color-extra-light': '#1b2639',
  '--el-border-color-dark': '#384a63',
  '--el-border-color-darker': '#415570',
  '--el-fill-color': '#28374f',
  '--el-fill-color-light': '#212e45',
  '--el-fill-color-lighter': '#1b273c',
  '--el-fill-color-extra-light': '#172033',
  '--el-fill-color-dark': '#30415c',
  '--el-fill-color-darker': '#394b69',
  // 表格等组件的底色映射到这里，必须不透明（否则固定列会透视出下面的内容）
  '--el-fill-color-blank': '#0f1829',
  '--el-box-shadow': '0 12px 32px 4px rgba(2, 8, 20, 0.45), 0 8px 20px rgba(2, 8, 20, 0.40)',
  '--el-box-shadow-light': '0 4px 12px rgba(2, 8, 20, 0.55)',
  '--el-box-shadow-lighter': '0 2px 8px rgba(2, 8, 20, 0.45)',
  '--el-box-shadow-dark': '0 16px 48px 16px rgba(2, 8, 20, 0.55), 0 12px 32px rgba(2, 8, 20, 0.55)',
  '--el-mask-color': 'rgba(4, 10, 22, 0.6)',
  '--el-mask-color-extra-light': 'rgba(4, 10, 22, 0.2)',
  '--netops-on-primary': ON_PRIMARY_DARK,
}

/** 生成某主题下主色 + 状态色的完整色阶变量；tintBase 为浅阶混合底（亮=白 / 暗=暗面底色） */
const scaleVars = (primary: string, status: Record<string, string>, tintBase: string, darkBase: string): Record<string, string> => {
  const put = (name: string, color: string, out: Record<string, string>) => {
    const s = scaleOf(color, tintBase, darkBase)
    out[`--el-color-${name}-light-3`] = s.light3
    out[`--el-color-${name}-light-5`] = s.light5
    out[`--el-color-${name}-light-7`] = s.light7
    out[`--el-color-${name}-light-8`] = s.light8
    out[`--el-color-${name}-light-9`] = s.light9
    out[`--el-color-${name}-dark-2`] = s.dark2
  }
  const out: Record<string, string> = { '--el-color-primary': primary, '--el-color-error': status.danger }
  put('primary', primary, out)
  for (const [name, color] of Object.entries(status)) {
    out[`--el-color-${name}`] = color
    put(name, color, out)
  }
  return out
}

// 亮 / 暗两套完整变量：中性色 + 色阶（键集合一致，切换时整体互换）
const CSS_VARS_LIGHT: Record<string, string> = {
  ...NEUTRAL_LIGHT,
  ...scaleVars(PRIMARY_LIGHT, STATUS_LIGHT, '#ffffff', '#000000'),
}

const CSS_VARS_DARK: Record<string, string> = {
  ...NEUTRAL_DARK,
  ...scaleVars(PRIMARY_DARK, STATUS_DARK, '#0f1829', '#0f1829'),
}

export const useThemeStore = defineStore('theme', () => {
  const stored = localStorage.getItem('darkMode')
  const isDark = ref<boolean>(
    stored !== null
      ? stored === 'true'
      : window.matchMedia('(prefers-color-scheme: dark)').matches,
  )

  const toggleDark = () => {
    isDark.value = !isDark.value
    localStorage.setItem('darkMode', String(isDark.value))
    applyTheme()
  }

  const setDark = (value: boolean) => {
    isDark.value = value
    localStorage.setItem('darkMode', String(value))
    applyTheme()
  }

  const applyTheme = () => {
    const d = isDark.value
    document.documentElement.classList.toggle('dark', d)
    document.body.setAttribute('theme', d ? 'dark' : 'light')

    const root = document.documentElement
    const vars = d ? CSS_VARS_DARK : CSS_VARS_LIGHT
    for (const [key, value] of Object.entries(vars)) {
      root.style.setProperty(key, value)
    }
  }

  applyTheme()

  return { isDark, toggleDark, setDark }
})
