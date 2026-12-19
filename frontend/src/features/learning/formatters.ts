// 模块职责：学情仪表盘纯展示格式化与轻量派生辅助（统计口径统一由 ./analysis 提供）。

import type { Exam } from '@/lib/api/learning'

/** 将分数格式化为紧凑中文展示文本，按录入精度保留最多两位小数。 */
export function formatScore(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return String(Number(value.toFixed(2)))
}

/** 将 0..100 的得分率格式化为一位小数百分比。 */
export function formatRate(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return `${value.toFixed(1)}%`
}

/** 将百分比值约束在 0..100 区间，供图表坐标使用。 */
export function clampPercent(value: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.max(0, Math.min(100, value))
}

/** 格式化得分率变化（百分点）。 */
export function formatRateDelta(delta: number): { label: string; tone: 'up' | 'down' | 'flat' } {
  const rounded = Math.round(delta * 10) / 10
  if (Math.abs(rounded) < 0.05) {
    return { label: '与上次持平', tone: 'flat' }
  }
  if (rounded > 0) {
    return { label: `较上次 +${rounded.toFixed(1)} 个百分点`, tone: 'up' }
  }
  return { label: `较上次 ${rounded.toFixed(1)} 个百分点`, tone: 'down' }
}

/** 格式化排名变化（名次越小代表越靠前）。 */
export function formatRankDelta(
  previousRank: number | null,
  currentRank: number | null,
): { label: string; tone: 'up' | 'down' | 'flat' } | null {
  if (
    previousRank === null
    || currentRank === null
    || !Number.isFinite(previousRank)
    || !Number.isFinite(currentRank)
  ) {
    return null
  }
  const diff = previousRank - currentRank
  if (diff === 0) return { label: '与上次持平', tone: 'flat' }
  if (diff > 0) return { label: `较上次 前进 ${diff} 名`, tone: 'up' }
  return { label: `较上次 后退 ${Math.abs(diff)} 名`, tone: 'down' }
}

/** 计算并格式化排名前百分比（如 "前 20.0%"）。 */
export function formatRankPercentile(rank: number | null, size: number | null): string | null {
  if (
    rank === null
    || size === null
    || !Number.isFinite(rank)
    || !Number.isFinite(size)
    || rank <= 0
    || size <= 0
  ) {
    return null
  }
  const pct = Math.min(100, (rank / size) * 100)
  return `前 ${pct.toFixed(1)}%`
}

/** 将 YYYY-MM-DD 格式化为中文月日（如 "11月12日"）。 */
export function formatDateCN(isoDate: string | null | undefined): string {
  if (!isoDate) return '未设日期'
  const match = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(isoDate.trim())
  if (!match) return isoDate
  const month = Number(match[2])
  const day = Number(match[3])
  return `${month}月${day}日`
}

/** 将 YYYY-MM-DD 格式化为简短坐标轴日期（如 "11-12"）。 */
export function formatShortDate(isoDate: string | null | undefined): string {
  if (!isoDate) return '—'
  const match = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(isoDate.trim())
  if (!match) return isoDate
  return `${match[2].padStart(2, '0')}-${match[3].padStart(2, '0')}`
}

/** 提取不重复的考试类别列表，按传入考试顺序（通常为新到旧）去重。 */
export function extractCategories(exams: Exam[]): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const exam of exams) {
    if (exam.category && !seen.has(exam.category)) {
      seen.add(exam.category)
      result.push(exam.category)
    }
  }
  return result
}

/** 生成安全的下载文件名。 */
export function sanitizeFilename(raw: string): string {
  const cleaned = raw.replace(/[\\/:*?"<>|\s]+/g, '-').replace(/-+/g, '-').replace(/^-|-$/g, '')
  return cleaned || '学情图表'
}

/** 截断坐标轴等紧凑区域的长文案。 */
export function truncateLabel(text: string, maxChars: number): string {
  if (text.length <= maxChars) return text
  return `${text.slice(0, Math.max(1, maxChars - 1))}…`
}
