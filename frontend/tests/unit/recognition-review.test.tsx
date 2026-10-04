import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse, delay } from 'msw'
import { describe, expect, it } from 'vitest'
import { RecognitionReview, RecognitionStatus } from '@/features/reviews/RecognitionReview'
import { CandidateEditor, type CandidateDraft } from '@/features/reviews/CandidateEditor'
import type { RecognitionReviewSummaryDto, ReviewContextDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const summary: RecognitionReviewSummaryDto = { comparison_status: 'conflicted', recheck_status: 'succeeded', unresolved_count: 0, suggestion_source: 'recheck', evidence_path: '/question-candidates/c1/recognition-review' }
const detail = { candidate_version: 1, question_key: 'q1', a: { status: 'succeeded', seconds: 2, original: { raw: { stem_markdown: '$x_1$' } } }, b: { status: 'succeeded', seconds: 3, original: { raw: { stem_markdown: '$x_2$' }, markdown: 'MinerU 原始 OCR' } }, comparison: { status: 'conflicted', conflicts: [{ id: 'c1', field: 'stem_markdown', a: { text: '$x_1$', start: 0, end: 5 }, b: { text: '$x_2$', start: 0, end: 5 } }] }, recheck: { status: 'succeeded', call_count: 1, seconds: 4, explanations: { c1: '按原图保留下标 2' }, unresolved: [], original: { suggestion: '只读建议' } } }
function panel() { return <RecognitionReview candidateId="c1" version={1} review={summary} /> }

describe('双路识别人工审核', () => {
  it.each([
    ['agreed', 'not_needed', '两路一致'], ['conflicted', 'succeeded', '两路不一致'],
    ['incomplete', 'not_needed', '未完成核验'], ['conflicted', 'uncertain', '复核不确定'],
    ['conflicted', 'failed', '一次视觉复核失败'], ['conflicted', 'outcome_unknown', '结果未知'],
  ] as const)('renders %s / %s without an approval success style', (comparison_status, recheck_status, label) => {
    render(<RecognitionStatus review={{ ...summary, comparison_status, recheck_status }} />)
    expect(screen.getByText(new RegExp(label))).toHaveTextContent('待人工核对')
    expect(screen.getByText(new RegExp(label)).className).not.toMatch(/green|emerald/)
  })
  it('leaves legacy candidates unchanged', () => {
    const { container } = render(<RecognitionStatus />)
    expect(container).toBeEmptyDOMElement()
  })
  it('loads only on expansion, keeps raw sections collapsed, and never mutates', async () => {
    let calls = 0
    server.use(http.get(`${BASE}/question-candidates/c1/recognition-review`, async () => { calls++; await delay(50); return HttpResponse.json(detail) }))
    const user = userEvent.setup()
    const { container } = render(panel())
    expect(calls).toBe(0)
    await user.click(screen.getByText('识别证据：A/B 原文、MinerU、冲突与耗时'))
    expect(await screen.findByRole('status')).toHaveTextContent('正在加载识别证据')
    await screen.findByText('A · 独立视觉识别原文')
    expect(container.querySelectorAll('details[open]')).toHaveLength(1)
    await user.click(screen.getByText('MinerU 原文'))
    expect(screen.getByText('MinerU 原始 OCR')).toBeVisible()
    await user.click(screen.getByText('一次视觉复核说明'))
    expect(screen.getByText(/按原图保留下标 2/)).toBeVisible()
    expect(screen.getByText(/已发起次数：1/)).toBeVisible()
    expect(calls).toBe(1)
  })
  it('shows retrieval failure and retries reading without model calls', async () => {
    let count = 0
    server.use(http.get(`${BASE}/question-candidates/c1/recognition-review`, () => ++count === 1 ? HttpResponse.json({ detail: 'unavailable' }, { status: 503 }) : HttpResponse.json(detail)))
    const user = userEvent.setup()
    render(panel())
    await user.click(screen.getByText('识别证据：A/B 原文、MinerU、冲突与耗时'))
    expect(await screen.findByRole('alert')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '重新读取证据' }))
    expect(await screen.findByText('A · 独立视觉识别原文')).toBeVisible()
    expect(count).toBe(2)
  })
  it('rejects evidence for a newer version instead of silently changing the draft', async () => {
    server.use(http.get(`${BASE}/question-candidates/c1/recognition-review`, () => HttpResponse.json({ ...detail, candidate_version: 2 })))
    const user = userEvent.setup()
    render(panel())
    await user.click(screen.getByText('识别证据：A/B 原文、MinerU、冲突与耗时'))
    expect(await screen.findByRole('alert')).toHaveTextContent('候选版本已变化')
    expect(screen.queryByText('A · 独立视觉识别原文')).toBeNull()
  })
})

it('keeps formula lists out of the editable suggestion and renders tables once in the main preview', () => {
  const stem = '第 1/2 题 $x_1^2$\n\n| 项目 | 数值 |\n| --- | --- |\n| 样本 | 17 |'
  const context: ReviewContextDto = {
    candidate: { id: 'c1', status: 'review_required', question_type: 'subjective', stem_text: stem, options_json: null, answer_text: null, solution_text: null, formulas: ['$x_1^2$'], figures: [], content_fingerprint: '', embedding_status: null, version: 1, hard_gate_failed: false, duplicate_of_question_id: null, recognition_review: summary },
    paper: { id: 'p1', paper_title: '离线 demo', standard_file_id: null, source_url: null }, formal_question: null, source: { page_range: null, markdown_span: null, block_ids: null }, relation_id: null,
  }
  const draft: CandidateDraft = { questionType: 'subjective', stem, options: [], answer: '', solution: '', figures: [] }
  render(<CandidateEditor context={context} draft={draft} repaired={false} busy={false} submissionDisabled={false} error={null} onDraftChange={() => {}} onSave={() => {}} onApprove={() => {}} onDuplicate={() => {}} onReject={() => {}} onNext={() => {}} />)
  const preview = screen.getByLabelText('题干预览')
  expect(preview.querySelectorAll('.katex')).toHaveLength(1)
  expect(within(preview).getAllByRole('table')).toHaveLength(1)
  expect(screen.queryByText('公式列表')).toBeNull()
  expect(screen.getByText('必须人工审核')).toBeVisible()
})
