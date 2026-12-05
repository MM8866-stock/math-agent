// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/usage.ts）。
/**
 * 模块职责：把模型用量统计的原始数值与状态枚举转成界面文案。
 * 金额在后端以百万分之一元（微元）存整数，这里只做展示换算，不参与计算。
 */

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

/**
 * 把微元金额转成人民币文案；未定价返回 null，由调用方显示「未定价」。
 * 金额超过 100 元时保留 2 位小数，否则保留 4 位，避免小额度被显示成 0。
 */
export function formatCost(micros: number | null | undefined): string | null {
  if (micros === null || micros === undefined) return null
  const yuan = micros / 1_000_000
  return `¥${yuan.toFixed(Math.abs(yuan) >= 100 ? 2 : 4)}`
}

/** 金额或「未定价」占位，供表格单元格直接使用。 */
export function formatCostOrPlaceholder(micros: number | null | undefined): string {
  return formatCost(micros) ?? '未定价'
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

const USAGE_PURPOSE_LABELS: Record<string, string> = {
  question_embedding: '题目向量模型',
  question_split: '切题模型',
  question_layout: '题目定位模型',
  question_extract_vision: '视觉识别模型',
  question_extract_text: '逐题文本识别模型',
  question_review: '审核模型',
  question_recognize_independent: '独立视觉识别',
  question_recognition_compare: '冲突比较',
  question_recognition_recheck: '一次视觉复核',
  metadata_analyze: '元数据分析模型',
  metadata_review: '元数据复核模型',
  question_enrichment: '题目初加工模型',
  question_retrieval_embedding: '派生检索向量',
  tests: '连接测试',
}

/** 用量分组的用途文案；连接测试是独立分组，不属于任何模型用途。 */
export function toUsagePurposeLabel(purpose: string): string {
  return USAGE_PURPOSE_LABELS[purpose] ?? '其他用途'
}

/** 用途来自计量记录，任务删除后仍可辨认；不根据可变标题猜测类型。 */
export function isMetadataUsage(purposes: ReadonlyArray<{ purpose: string }>): boolean {
  return purposes.some(({ purpose }) => purpose === 'metadata_analyze' || purpose === 'metadata_review')
}
