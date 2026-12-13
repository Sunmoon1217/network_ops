import type { LinkPoint } from '@dashboard/types'

// 使用率超过该百分比（%）的采样记为不健康；口径与分档见 handbook/dashboard.md「链路健康度口径」
const OVER_THRESHOLD = 90

/** 链路健康度统计：health = 1 - (使用率 > 90% 的采样值个数 / 全部采样值个数)，无样本时为 null。

 * `keys` 传入 `scope/subject` 键集合时只统计这些链路（分类型健康度），缺省统计全部。
 * 同时返回 over / total（超阈值与总采样数）与 links（有数值样本的链路数），供卡片副文案使用。
 */
export const linkHealth = (points: LinkPoint[], keys?: Set<string>) => {
  let over = 0
  let total = 0
  const links = new Set<string>()
  for (const point of points) {
    for (const [scope, scoped] of Object.entries(point.data)) {
      for (const [subject, value] of Object.entries(scoped)) {
        if (keys && !keys.has(`${scope}/${subject}`)) continue
        if (typeof value !== 'number' || !Number.isFinite(value)) continue
        total += 1
        links.add(`${scope}/${subject}`)
        if (value > OVER_THRESHOLD) over += 1
      }
    }
  }
  return { health: total ? 1 - over / total : null, over, total, links: links.size }
}
