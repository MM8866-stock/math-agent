// 模块职责：前端自动化测试（frontend/tests/unit/candidate-review-reason.test.tsx）。
// 审核工作台候选题徽标的复核原因：只有仍待审（review_required）且有明确查重证据时，
// 才把“建议复核”细化为相似/疑似重复；人工识别复核与硬门禁优先，不被查重文案盖掉；
// AI 图文审核通过时补一句为什么仍需确认；历史状态与无依据场景不出现重复暗示；
// 按钮与禁用规则完全不变。

import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { CandidateEditor, type CandidateDraft } from '@/features/reviews/CandidateEditor'
import type { AiReviewDto, CandidateDto, RecognitionReviewSummaryDto, ReviewContextDto } from '@/lib/api'

/** 生产上报的待审场景：AI 图文审核通过、无硬门禁，仅因题库相似题转人工。 */
const reportedEvidence = {
  reason: 'similar',
  suggestion_only: true,
  similar_matches: [{ similarity: 0.9467, question_id: 'q1' }],
  automatic_review: { status: 'needs_review', reason: 'duplicate_requires_review' },
}
const PASSED_AI: AiReviewDto = { status: 'passed' }
const EXPLANATION = '图文审核已通过；发现题库相似题，请确认是否重复。'
const SIMILAR_BADGE = '发现相似题，待确认'
const DUPLICATE_BADGE = '疑似重复，待确认'
const recognition: RecognitionReviewSummaryDto = {
  comparison_status: 'agreed', recheck_status: 'not_needed', unresolved_count: 0, suggestion_source: null, evidence_path: '/question-candidates/candidate-1/recognition-review',
}

const draft: CandidateDraft = {
  questionType: 'choice',
  stem: '已知集合 A…',
  options: [{ label: null, text: '1' }, { label: null, text: '2' }],
  answer: 'A',
  solution: '解析正文',
  figures: [],
}

function candidate(overrides: Partial<CandidateDto> = {}): CandidateDto {
  return {
    id: 'candidate-1',
    status: 'review_required',
    question_type: 'choice',
    stem_text: draft.stem,
    options_json: ['1', '2'],
    answer_text: draft.answer,
    solution_text: draft.solution,
    formulas: null,
    figures: [],
    content_fingerprint: 'd'.repeat(64),
    embedding_status: 'ready',
    version: 1,
    hard_gate_failed: false,
    duplicate_of_question_id: null,
    question_no: '12',
    split_evidence: {},
    duplicate_evidence: null,
    ai_review: PASSED_AI,
    ...overrides,
  }
}

function editor(overrides: Partial<CandidateDto> = {}, props: { busy?: boolean; submissionDisabled?: boolean } = {}) {
  const context: ReviewContextDto = {
    candidate: candidate(overrides),
    paper: { id: 'paper-1', paper_title: '2026年徐汇期末', standard_file_id: null, source_url: null },
    formal_question: null,
    source: { page_range: { start: 1, end: 1 }, markdown_span: { start: 0, end: 20 }, block_ids: ['block-1'] },
    relation_id: null,
  }
  return (
    <CandidateEditor
      context={context}
      draft={draft}
      repaired={false}
      busy={props.busy ?? false}
      submissionDisabled={props.submissionDisabled ?? false}
      error={null}
      onDraftChange={() => {}}
      onSave={() => {}}
      onApprove={() => {}}
      onDuplicate={() => {}}
      onReject={() => {}}
      onNext={() => {}}
    />
  )
}

const panel = () => within(screen.getByRole('region', { name: '候选题编辑' }))
const aiPanel = () => within(screen.getByRole('region', { name: 'AI审核' }))

describe('候选题复核原因文案', () => {
  it('生产待审场景显示相似题待确认和通过后仍要确认重复的原因，绿色 AI 状态保留', () => {
    render(editor({ duplicate_evidence: reportedEvidence, ai_review: PASSED_AI }))
    expect(panel().getByText(SIMILAR_BADGE)).toBeVisible()
    expect(panel().queryByText(DUPLICATE_BADGE)).not.toBeInTheDocument()
    expect(panel().getByText(EXPLANATION)).toBeVisible()
    // 查重文案不能盖掉原有 AI 图文审核结论与绿色通过样式。
    expect(aiPanel().getByText('AI审核通过')).toBeVisible()
    expect(screen.getByRole('region', { name: 'AI审核' }).className).toContain('emerald')
    // 没有硬门禁时不应同时出现“必须审核”的质量提示。
    expect(panel().queryByText('质量提示')).not.toBeInTheDocument()
  })

  it.each([
    ['仅相似题匹配', { reason: 'similar', suggestion_only: true, similar_matches: [{ similarity: 0.9467, question_id: 'q1' }] }],
    ['仅自动审核要求复核', { suggestion_only: true, automatic_review: { status: 'needs_review', reason: 'duplicate_requires_review' } }],
  ])('%s 也识别为相似题待确认', (_label, evidence) => {
    render(editor({ duplicate_evidence: evidence }))
    expect(panel().getByText(SIMILAR_BADGE)).toBeVisible()
    expect(panel().getByText(EXPLANATION)).toBeVisible()
  })

  it('明确的高相似/结构冲突证据用疑似重复，不与相似题混为一谈', () => {
    render(editor({ duplicate_evidence: { reason: 'duplicate_suggestion', suggestion_only: true, similarity: 0.99 } }))
    expect(panel().getByText(DUPLICATE_BADGE)).toBeVisible()
    expect(panel().queryByText(SIMILAR_BADGE)).not.toBeInTheDocument()
  })

  it('双路识别人工复核优先，查重证据不替换徽标也不补重复解释', () => {
    render(editor({ duplicate_evidence: reportedEvidence, recognition_review: recognition }))
    expect(panel().getByText('必须人工审核')).toBeVisible()
    expect(panel().queryByText(SIMILAR_BADGE)).not.toBeInTheDocument()
    expect(panel().queryByText(EXPLANATION)).not.toBeInTheDocument()
    // 识别复核区照常显示，没有被查重提示挤掉。
    expect(panel().getByText('两路一致 · 待人工核对')).toBeVisible()
  })

  it('硬门禁优先，质量提示照常显示且不出现查重待确认文案', () => {
    render(editor({ duplicate_evidence: reportedEvidence, hard_gate_failed: true, split_evidence: { hard_gate_reasons: ['missing_options'] } }))
    expect(panel().getByText('必须审核')).toBeVisible()
    expect(panel().getByText('质量提示')).toBeVisible()
    expect(panel().getByText('选择题选项不完整')).toBeVisible()
    expect(panel().queryByText(SIMILAR_BADGE)).not.toBeInTheDocument()
    expect(panel().queryByText(EXPLANATION)).not.toBeInTheDocument()
  })

  it.each([
    ['AI 审核发现疑问', { status: 'needs_review' }],
    ['尚无 AI 审核记录', null],
  ])('%s 时保留相似题待确认，但不宣称图文审核已通过', (_label, aiReview) => {
    render(editor({ duplicate_evidence: reportedEvidence, ai_review: aiReview as AiReviewDto | null }))
    expect(panel().getByText(SIMILAR_BADGE)).toBeVisible()
    expect(panel().queryByText(EXPLANATION)).not.toBeInTheDocument()
  })

  it.each(['approved', 'rejected'])('历史状态 %s 的旧查重证据不误显示待确认', (status) => {
    render(editor({ status, duplicate_evidence: reportedEvidence }))
    expect(panel().queryByText(SIMILAR_BADGE)).not.toBeInTheDocument()
    expect(panel().queryByText(DUPLICATE_BADGE)).not.toBeInTheDocument()
    expect(panel().queryByText(EXPLANATION)).not.toBeInTheDocument()
    expect(panel().getByText('建议复核')).toBeVisible()
  })

  it('查重依据缺失或格式无效时只说建议复核，不提重复', () => {
    const view = render(editor({ duplicate_evidence: null }))
    expect(panel().getByText('建议复核')).toBeVisible()
    view.rerender(editor({ duplicate_evidence: ['similar'] as unknown as Record<string, unknown> }))
    expect(panel().getByText('建议复核')).toBeVisible()
    expect(panel().queryByText(/重复/)).not.toBeInTheDocument()
    expect(panel().queryByText(EXPLANATION)).not.toBeInTheDocument()
  })

  it('文案调整不改变操作按钮与禁用规则', () => {
    const view = render(editor({ duplicate_evidence: reportedEvidence }))
    expect(panel().getAllByRole('button').map((button) => button.textContent)).toEqual(
      ['编辑题目', '保存修改', '通过并保存', '关联相似题', '拒绝候选', '下一题'],
    )
    for (const name of ['保存修改', '通过并保存', '关联相似题', '拒绝候选', '下一题']) {
      expect(panel().getByRole('button', { name })).toBeEnabled()
    }

    view.rerender(editor({ duplicate_evidence: reportedEvidence }, { busy: true }))
    // busy 时“保存修改”显示为“处理中”，除“编辑题目”外的审核动作都不可用。
    for (const name of ['处理中', '通过并保存', '关联相似题', '拒绝候选', '下一题']) {
      expect(panel().getByRole('button', { name })).toBeDisabled()
    }

    view.rerender(editor({ duplicate_evidence: reportedEvidence }, { submissionDisabled: true }))
    for (const name of ['保存修改', '通过并保存', '关联相似题', '拒绝候选']) {
      expect(panel().getByRole('button', { name })).toBeDisabled()
    }
    expect(panel().getByRole('button', { name: '下一题' })).toBeEnabled()
  })

  it('AI 审核失败时右上角显示红色「必须人工核对」，绝不误标为「建议复核」', () => {
    const failedAi: AiReviewDto = {
      status: 'failed',
      display: { status: 'failed', failure_reason: 'latex_invalid', items: [] },
    }
    render(editor({ ai_review: failedAi, duplicate_evidence: null }))
    const badge = panel().getByText('必须人工核对')
    expect(badge).toBeVisible()
    expect(badge.className).toContain('bg-red-50')
    expect(badge.className).toContain('text-red-700')
    expect(panel().queryByText('建议复核')).not.toBeInTheDocument()
  })

  it('AI 审核失败但命中更前置阻塞时保留前置红色标签，不被「必须人工核对」覆盖', () => {
    const failedAi: AiReviewDto = {
      status: 'failed',
      display: { status: 'failed', failure_reason: 'timeout', items: [] },
    }
    const view = render(editor({ ai_review: failedAi, hard_gate_failed: true }))
    const gateBadge = panel().getByText('必须审核')
    expect(gateBadge).toBeVisible()
    expect(gateBadge.className).toContain('bg-red-50')
    expect(panel().queryByText('必须人工核对')).not.toBeInTheDocument()

    view.rerender(editor({ ai_review: failedAi, recognition_review: recognition }))
    const recognitionBadge = panel().getByText('必须人工审核')
    expect(recognitionBadge).toBeVisible()
    expect(recognitionBadge.className).toContain('bg-red-50')

    view.rerender(editor({ ai_review: failedAi, manual_content_required: true }))
    const manualBadge = panel().getByText('待人工补录')
    expect(manualBadge).toBeVisible()
    expect(manualBadge.className).toContain('bg-red-50')
  })

  it('AI 审核待人工确认时右上角显示琥珀色「待人工确认」，passed 与查重提示亦使用琥珀色分级', () => {
    const headerBadge = () => {
      const header = panel().getByRole('heading', { name: '题目预览' }).parentElement?.parentElement
      const badge = header?.querySelector('span')
      if (!badge) throw new Error('缺少题目预览右上角状态标签')
      return badge
    }

    const needsReviewAi: AiReviewDto = {
      status: 'needs_review',
      display: {
        status: 'needs_review',
        items: [{ field: 'stem_text', issue_type: 'ambiguous', action: 'none', outcome: 'pending' }],
      },
    }
    const view = render(editor({ ai_review: needsReviewAi, duplicate_evidence: null }))
    expect(headerBadge()).toHaveTextContent('待人工确认')
    expect(headerBadge().className).toContain('bg-amber-50')
    expect(headerBadge().className).toContain('text-amber-800')
    expect(panel().queryByText('建议复核')).not.toBeInTheDocument()

    view.rerender(editor({ ai_review: PASSED_AI, duplicate_evidence: null }))
    expect(headerBadge()).toHaveTextContent('建议复核')
    expect(headerBadge().className).toContain('bg-amber-50')
    expect(headerBadge().className).toContain('text-amber-800')

    view.rerender(editor({ ai_review: PASSED_AI, duplicate_evidence: reportedEvidence }))
    expect(headerBadge()).toHaveTextContent(SIMILAR_BADGE)
    expect(headerBadge().className).toContain('bg-amber-50')
    expect(headerBadge().className).toContain('text-amber-800')
  })
})
