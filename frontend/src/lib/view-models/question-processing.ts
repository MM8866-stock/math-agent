import type { ProcessingStatus } from '@/lib/api'

export const PROCESSING_LABELS: Record<ProcessingStatus, string> = {
  pending: '待加工', queued: '已排队', running: '加工中', ready: '已就绪',
  needs_review: '待复核', failed: '加工失败', stale: '结果已过期',
}
export const processingLabel = (status: ProcessingStatus) => PROCESSING_LABELS[status] || '状态未知'
const SCOPE_LABELS: Record<string, string> = { hs_required: '必修', hs_required_plus_selective: '必修及选择性必修', prerequisite: '工具前置' }
export const scopeLabel = (scope: string) => SCOPE_LABELS[scope] || scope
