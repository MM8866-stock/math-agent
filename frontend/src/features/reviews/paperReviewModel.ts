import type { PaperCandidateDto, ReviewPaperDto } from '@/lib/api/paper-reviews'

export function isPendingReview(item: PaperCandidateDto) {
  return item.status === 'review_required' || (item.status === 'approved' && item.review_route === 'provisional')
}

export function candidateReviewLabel(item: PaperCandidateDto) {
  if (item.regeneration_status === 'queued') return '等待重生成'
  if (item.regeneration_status === 'running') return '重生成中'
  if (item.regeneration_status === 'failed') return '重生成失败'
  if (isPendingReview(item)) return item.regenerated_from_id ? '重生成完成，待复审' : item.review_route === 'provisional' ? '建议复核' : '待审核'
  if (item.status === 'rejected') return item.regeneration_status === 'completed' ? '已拒绝 · 已生成新版本' : '已拒绝 · 待重生成'
  if (item.status === 'duplicate') return '已关联相似题'
  if (item.status === 'approved') return '已通过'
  return '历史版本'
}

const paperTitleCache = new Map<string, string>()

export function rememberPaperTitle(paperId: string, title: string) {
  if (!paperId || !title.trim()) return
  if (paperTitleCache.size >= 100 && !paperTitleCache.has(paperId)) {
    const oldest = paperTitleCache.keys().next().value
    if (oldest !== undefined) paperTitleCache.delete(oldest)
  }
  paperTitleCache.set(paperId, title)
}

export function getRememberedPaperTitle(paperId: string): string | null {
  return paperTitleCache.get(paperId) ?? null
}

export function paperApprovalPercent(paper: ReviewPaperDto): number {
  if (paper.total_count <= 0) return 0
  return Math.max(0, Math.min(100, Math.round((paper.approved_count / paper.total_count) * 100)))
}

export function paperReviewLabel(paper: ReviewPaperDto) {
  if (paper.status === 'approved_with_repairs') return '部分题目已通过 · 待修复／复审'
  if (paper.status === 'approved') return '全部题目已通过'
  if (paper.status === 'rejected') return '待重生成'
  return '待审核'
}
