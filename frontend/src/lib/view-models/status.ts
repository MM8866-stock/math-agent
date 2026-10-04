// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/status.ts）。
/**
 * 模块职责：把后端状态字符串统一映射为中文文案与语义色调。
 */

/** 状态色调，决定状态徽标的配色语义。 */
export type StatusTone = 'neutral' | 'info' | 'success' | 'warning' | 'danger'

/** 状态的展示形式：中文文案加色调。 */
export interface StatusView {
  label: string
  tone: StatusTone
}

const statuses: Record<string, StatusView> = {
  active: { label: '已入库', tone: 'success' },
  provisional: { label: '建议复核', tone: 'warning' },
  review_required: { label: '必须审核', tone: 'danger' },
  duplicate: { label: '已判定重复', tone: 'info' },
  approved: { label: '已通过', tone: 'success' },
  rejected: { label: '已拒绝', tone: 'neutral' },
  superseded: { label: '已被替代', tone: 'neutral' },
  processing: { label: '处理中', tone: 'info' },
  pending: { label: '等待处理', tone: 'neutral' },
  queued: { label: '等待处理', tone: 'neutral' },
  running: { label: '处理中', tone: 'info' },
  paused: { label: '已暂停', tone: 'warning' },
  cancelled: { label: '已取消', tone: 'neutral' },
  failed: { label: '处理失败', tone: 'danger' },
  succeeded: { label: '已完成', tone: 'success' },
  success: { label: '成功', tone: 'success' },
  completed: { label: '已完成', tone: 'success' },
  skipped_duplicate: { label: '已跳过重复试卷', tone: 'info' },
  result_deleted: { label: '结果已删除', tone: 'neutral' },
  awaiting_region_review: { label: '待校对裁剪', tone: 'warning' },
  finalized: { label: '审核已定稿', tone: 'success' },
  draft: { label: '草稿', tone: 'neutral' },
  testing: { label: '测试中', tone: 'info' },
  ready: { label: '待启用', tone: 'info' },
  rebuilding: { label: '重建中', tone: 'info' },
  switching: { label: '切换中', tone: 'info' },
  retired: { label: '已停用', tone: 'neutral' },
}

/** 把后端状态字符串翻成展示视图；未知状态在开发环境会打印警告。 */
export function toStatusView(status: string | null | undefined): StatusView {
  if (status && statuses[status]) {
    return statuses[status]
  }
  if (process.env.NODE_ENV !== 'production') {
    console.warn('Unknown UI status:', status)
  }
  return { label: '状态未知', tone: 'neutral' }
}
