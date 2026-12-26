import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { CandidateReviewRecord } from '@/features/reviews/CandidateReviewRecord'
import { PaperReviewDetail } from '@/features/reviews/PaperReviewDetail'
import type { PaperCandidateDto } from '@/lib/api/paper-reviews'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const PAPER = 'paper-1'

function summary(patch: Record<string, number> = {}) {
  return {
    paper_id: PAPER, paper_title: '数学试卷', total_count: 5, pending_count: 2, approved_count: 3, manual_approved_count: 0,
    rejected_count: 0, regenerating_count: 0, regeneration_failed_count: 0, ...patch,
  }
}

function serve(paper: ReturnType<typeof summary>, onFinalize?: () => Response | Promise<Response>) {
  const calls: string[] = []
  server.use(
    http.get(`${BASE}/reviews/papers/:paper/candidates`, () => HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20, paper })),
    http.post(`${BASE}/reviews/papers/:paper/finalize-partial`, ({ params }) => {
      calls.push(String(params.paper))
      return onFinalize ? onFinalize() : HttpResponse.json({ status: 'finalized', partial: true, published_count: 3, held_count: 2, rejected_count: 0 })
    }),
  )
  return calls
}

describe('部分登记入口', () => {
  it('有已通过题且仍有未审题时，二次确认后才登记并提示补入', async () => {
    const calls = serve(summary())
    render(<PaperReviewDetail paperId={PAPER} />)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: '先登记已通过的题' }))
    expect(calls).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: '确认登记已通过的题' }))
    expect(await screen.findByRole('status')).toHaveTextContent('已登记 3 题；另有 2 题待审核，通过后会自动补入。')
    expect(calls).toEqual([PAPER])
  })

  it('人工复审通过数包含在已通过数内，不重复相加', async () => {
    serve(summary({ approved_count: 3, manual_approved_count: 2, pending_count: 2 }))
    render(<PaperReviewDetail paperId={PAPER} />)
    expect(await screen.findByText(/可以先登记已通过的 3 题/)).toBeVisible()
  })

  it('取消确认不发请求', async () => {
    const calls = serve(summary())
    render(<PaperReviewDetail paperId={PAPER} />)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: '先登记已通过的题' }))
    await user.click(screen.getByRole('button', { name: '取消' }))
    expect(screen.getByRole('button', { name: '先登记已通过的题' })).toBeVisible()
    expect(calls).toHaveLength(0)
  })

  it.each([
    ['没有已通过的题', { approved_count: 0, pending_count: 5 }],
    ['全部已通过', { approved_count: 5, pending_count: 0 }],
  ])('%s时不显示入口', async (_name, patch) => {
    serve(summary(patch))
    render(<PaperReviewDetail paperId={PAPER} />)
    await screen.findByText(/整卷进度/)
    expect(screen.queryByRole('button', { name: '先登记已通过的题' })).toBeNull()
  })

  it('服务端拒绝时显示错误且入口保留', async () => {
    serve(summary(), () => HttpResponse.json(
      { error: { code: 'VALIDATION_ERROR', message: '仅组卷网试卷支持部分登记' } }, { status: 422 },
    ))
    render(<PaperReviewDetail paperId={PAPER} />)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: '先登记已通过的题' }))
    await user.click(screen.getByRole('button', { name: '确认登记已通过的题' }))
    await waitFor(() => expect(screen.getByRole('alert')).toBeVisible())
    expect(screen.getByRole('button', { name: '先登记已通过的题' })).toBeVisible()
  })
})

describe('已登记题的记录页', () => {
  const item = {
    id: 'candidate-1', paper_id: PAPER, paper_title: '数学试卷', question_no: '1', source_order: 1,
    stem_text: '已登记的题干', status: 'approved', rejection_reason: null, regeneration_status: null, version: 1,
  } as unknown as PaperCandidateDto

  function serveContext(formalQuestion: { id: string } | null) {
    server.use(http.get(`${BASE}/question-candidates/:candidateId/review-context`, () => HttpResponse.json({
      candidate: { id: item.id, status: 'approved', stem_text: item.stem_text, version: 1, figures: null, options_json: null },
      paper: { id: PAPER, paper_title: '数学试卷', standard_file_id: null, source_url: null },
      formal_question: formalQuestion, source: { page_range: null, markdown_span: null, block_ids: null }, relation_id: null,
    })))
  }

  it('提示到题库中修改并给出该题链接', async () => {
    serveContext({ id: 'question-1' })
    render(<CandidateReviewRecord item={item} history={false} onClose={() => {}} onChanged={() => {}} />)
    expect(await screen.findByRole('link', { name: '到题库中修改' })).toHaveAttribute('href', '/questions/question-1')
  })

  it('尚未登记的已通过题不提示', async () => {
    serveContext(null)
    render(<CandidateReviewRecord item={item} history={false} onClose={() => {}} onChanged={() => {}} />)
    await waitFor(() => expect(screen.queryByText('正在加载题目记录…')).toBeNull())
    expect(screen.queryByRole('link', { name: '到题库中修改' })).toBeNull()
  })
})
