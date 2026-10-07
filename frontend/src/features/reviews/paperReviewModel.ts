import { PaperReviewProblem } from './paperReviewErrors'
import { getReviewContext, type ReviewBatchItemDto } from '@/lib/api'
import { listPaperCandidates, type PaperApprovalDto, type PaperCandidateDto, type ReviewPaperDto } from '@/lib/api/paper-reviews'
import { evidenceProblems, reviewTokens } from './sourceReview'
import { batchMaterialProblem } from './reviewMaterialGate'

export function isPendingReview(item: PaperCandidateDto) {
  return item.status === 'review_required' || (item.status === 'approved' && item.review_route === 'provisional')
}

export function needsRegeneration(item: PaperCandidateDto) {
  return item.status === 'rejected' && (!item.regeneration_status || item.regeneration_status === 'failed')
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

export function paperReviewLabel(paper: ReviewPaperDto) {
  if (paper.status === 'approved_with_repairs') return '已通过 · 仍有题目待修复／复审'
  if (paper.status === 'approved') return '已完成'
  if (paper.status === 'rejected') return '待重生成'
  return '待审核'
}

export async function preparePaperApproval(paperId: string, signal: AbortSignal): Promise<PaperApprovalDto> {
  const snapshot: PaperCandidateDto[] = []
  const seen = new Set<string>()
  let page = 1
  let total: number | null = null
  const current = () => signal.throwIfAborted()
  do {
    current()
    const result = await listPaperCandidates(paperId, { status: 'all', page, page_size: 100 }, signal)
    current()
    if (total === null) total = result.total
    if (!Number.isInteger(total) || total < 0 || result.total !== total || result.page !== page ||
        result.items.length > 100 || (snapshot.length < total && !result.items.length)) {
      throw new PaperReviewProblem('本卷列表在读取过程中发生变化，请刷新后重新核对。')
    }
    for (const item of result.items) {
      if (item.paper_id !== paperId || seen.has(item.id)) throw new PaperReviewProblem('题目所属试卷或分页范围发生变化，不能提交。')
      seen.add(item.id)
      snapshot.push(item)
    }
    page += 1
  } while (snapshot.length < total)
  if (snapshot.length !== total) throw new PaperReviewProblem('本卷题目数量发生变化，请重新核对。')

  const payload: PaperApprovalDto = { items: [], rejected_items: [] }
  const created: string[] = []
  try {
    for (const item of snapshot) {
      const approve = isPendingReview(item)
      if (!approve && !needsRegeneration(item)) continue
      if (!approve && !item.rejection_reason?.trim()) throw new PaperReviewProblem(`第 ${item.question_no || item.source_order} 题缺少修改建议，请先补充。`)
      current()
      const context = await getReviewContext(item.id)
      current()
      const candidate = context.candidate
      if (context.paper.id !== paperId || candidate.id !== item.id || candidate.version !== item.version || candidate.status !== item.status ||
          (item.question_version !== null && item.question_version !== undefined && context.formal_question?.version !== item.question_version)) {
        throw new PaperReviewProblem('题目版本或审核状态发生变化，请刷新后重新核对。')
      }
      const tokens = reviewTokens(candidate)
      if (approve && tokens.kind === 'incomplete') throw new PaperReviewProblem('材料摘要不完整，不能据此通过。')
      if (approve && tokens.kind === 'confirmed') {
        const problem = await batchMaterialProblem(item.id, tokens, evidenceProblems(candidate.split_evidence), signal, created, candidate)
        current()
        if (problem) throw new PaperReviewProblem(problem)
      }
      const entry: ReviewBatchItemDto = {
        id: item.id, version: candidate.version,
        ...(context.formal_question ? { question_version: context.formal_question.version } : {}),
        ...(tokens.kind === 'confirmed' ? { bundle_hash: tokens.bundleHash, content_hash: tokens.contentHash } : {}),
      }
      if (approve) payload.items.push(entry)
      else payload.rejected_items.push(entry)
    }
    if (!payload.items.length && !payload.rejected_items.length) {
      if (snapshot.some((item) => item.regeneration_status === 'queued' || item.regeneration_status === 'running')) {
        throw new PaperReviewProblem('本卷仍有题目正在等待重生成或重生成中，请等待生成完成并人工复审后再登记试卷库。')
      }
      if (!snapshot.some((item) => item.status === 'approved' || item.status === 'duplicate')) {
        throw new PaperReviewProblem('本卷尚无已批准题目，不能登记试卷库。')
      }
    }
    return payload
  } finally {
    created.forEach((url) => URL.revokeObjectURL(url))
  }
}
