// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/usage.ts）。
/**
 * 模块职责：把模型用量统计的原始数值与状态枚举转成界面文案。
 * 金额在后端以百万分之一元（微元）存整数，这里只做展示换算，不参与计算。
 */

import type { ModelUsageCallDto } from '@/lib/api'
import type { StatusView } from './status'


const TOKEN_UNITS = [
  { threshold: 1e9, divisor: 1e9, suffix: 'B' },
  { threshold: 1e6, divisor: 1e6, suffix: 'M' },
  { threshold: 1e4, divisor: 1e3, suffix: 'K' },
]

/** 把 token 数缩写成易读形式；未知用量返回占位符而不是 0。 */
export function formatTokens(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  const unit = TOKEN_UNITS.find((item) => value >= item.threshold)
  if (!unit) return value.toLocaleString('zh-CN')
  const scaled = value / unit.divisor
  return `${scaled.toFixed(scaled >= 100 ? 0 : scaled >= 10 ? 1 : 2)}${unit.suffix}`
}

/** 完整 token 数，带千分位，用于表格与提示文本。 */
export function formatFullTokens(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return value.toLocaleString('zh-CN')
}

/** 金额按整数微元计；保留有效小数位，使一微元也可见。 */
export function formatCost(micros: number | null | undefined): string | null {
  if (micros == null) return null
  const yuan = micros / 1_000_000
  const minimumDigits = Math.abs(yuan) >= 100 ? 2 : 4
  const [whole, fraction] = yuan.toFixed(6).split('.')
  const digits = fraction.replace(/0+$/, '').padEnd(minimumDigits, '0')
  return `¥${whole}.${digits}`
}

export function formatCostOrPlaceholder(micros: number | null | undefined): string {
  return formatCost(micros) ?? '暂无可核算费用'
}

const MISSING_COST = {
  missing_usage: '上游未返回用量',
  missing_breakdown: '缺少分项 Token 用量',
  missing_input: '缺少输入 Token 用量',
  missing_output: '缺少输出 Token 用量',
  missing_rate: '暂无适用的系统 API 单价',
  unavailable: '金额无法核算',
} as const

export function formatCallCost(call: Pick<ModelUsageCallDto, 'cost_micros' | 'cost_status'>): string {
  const amount = formatCost(call.cost_micros)
  if (amount !== null) return amount
  return call.cost_status === 'known' ? '暂无可核算费用' : MISSING_COST[call.cost_status]
}

const USAGE_STATUS: Record<string, StatusView> = {
  succeeded: { label: '成功', tone: 'success' },
  upstream_error: { label: '限流/服务端错误', tone: 'danger' },
  timeout: { label: '超时', tone: 'warning' },
  network_error: { label: '网络错误', tone: 'danger' },
  invalid_response: { label: '响应无效', tone: 'warning' },
  cancelled: { label: '已取消', tone: 'neutral' },
  other: { label: '其他错误', tone: 'neutral' },
}

/** 单次调用状态的中文文案；未知状态不猜测含义，直接标注为其他错误。 */
export function toUsageStatusView(status: string): StatusView {
  return USAGE_STATUS[status] ?? { label: '其他错误', tone: 'neutral' }
}

/** 用途来自计量记录，任务删除后仍可辨认；不根据可变标题猜测类型。 */
export function isMetadataUsage(purposes: ReadonlyArray<{ purpose: string }>): boolean {
  return purposes.some(({ purpose }) => purpose === 'metadata_analyze' || purpose === 'metadata_review')
}
