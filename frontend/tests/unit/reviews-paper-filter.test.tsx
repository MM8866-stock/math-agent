// 模块职责：前端自动化测试（frontend/tests/unit/reviews-paper-filter.test.tsx）。

import { screen, waitFor } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const PAPER = '4436e100-d263-48ee-b08e-477c766b53b6'
const OTHER_PAPER = '11111111-2222-3333-4444-555555555555'
const TITLE = '空间向量及其运算（易）(学生版)'

function reviewItem(overrides: Record<string, unknown> = {}) {
  return {
    id: 'candidate-1',
    review_route: 'required',
    status: 'review_required',
    question_type: 'choice',
    stem_text: '已知平行六面体…',
    question_no: '16',
    paper_id: OTHER_PAPER,
    paper_title: '另一套试卷',
    question_id: null,
    quality_status: null,
    version: 1,
    ...overrides,
  }
}

function reviewContext() {
  return {
    candidate: {
      id: 'candidate-1',
      status: 'review_required',
      question_type: 'choice',
      stem_text: '已知平行六面体…',
      options_json: ['1', '2'],
      answer_text: null,
      solution_text: null,
      formulas: null,
      figures: [],
      content_fingerprint: 'd'.repeat(64),
      embedding_status: 'ready',
      version: 1,
      hard_gate_failed: true,
      duplicate_of_question_id: null,
      question_no: '16',
      page_range: { start: 3, end: 4 },
      markdown_span: { start: 0, end: 20 },
      block_ids: ['block-1'],
      split_evidence: { problems: [] },
      duplicate_evidence: null,
      bundle_hash: null,
      content_hash: null,
    },
    paper: { id: PAPER, paper_title: TITLE, standard_file_id: null },
    formal_question: null,
    source: { page_range: { start: 3, end: 4 }, markdown_span: { start: 0, end: 20 }, block_ids: ['block-1'] },
    relation_id: null,
  }
}

function serveQueue(calls: string[]) {
  server.use(
    http.get(`${BASE}/reviews`, ({ request }) => {
      const url = new URL(request.url)
      calls.push(url.search)
      const paperId = url.searchParams.get('paper_id')
      const items = paperId === PAPER
        ? [reviewItem({ paper_id: PAPER, paper_title: TITLE })]
        : [reviewItem(), reviewItem({ id: 'candidate-2', paper_id: PAPER, paper_title: TITLE })]
      return HttpResponse.json({ items, total: items.length, page: 1, page_size: 20 })
    }),
    http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext())),
  )
}

describe('审核队列的试卷过滤', () => {
  it('从导入中心带 paper 进入时只看这套试卷，并可切回全部', async () => {
    const calls: string[] = []
    serveQueue(calls)
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId={PAPER} />)

    expect(await screen.findByText(/只显示《空间向量及其运算（易）\(学生版\)》的候选题。/)).toBeInTheDocument()
    expect(calls[0]).toContain(`paper_id=${PAPER}`)

    await user.click(screen.getByRole('button', { name: '查看全部试卷' }))
    await waitFor(() => expect(calls.some((search) => !search.includes('paper_id'))).toBe(true))
    await waitFor(() => expect(screen.queryByText(/只显示《/)).toBeNull())
  })

  it('不带参数进入时保持全部队列且不显示过滤提示', async () => {
    const calls: string[] = []
    serveQueue(calls)
    render(<ReviewWorkbench />)

    expect(await screen.findByRole('heading', { name: '审核中心' })).toBeInTheDocument()
    expect(calls[0]).not.toContain('paper_id')
    expect(screen.queryByRole('button', { name: '查看全部试卷' })).toBeNull()
  })
  it('在审核队列中渲染题干数学并为空题干显示占位', async () => {
    server.use(
      http.get(`${BASE}/reviews`, () => HttpResponse.json({
        items: [
          reviewItem({ stem_text: '已知 $x^2$' }),
          reviewItem({ id: 'candidate-2', stem_text: '' }),
        ],
        total: 2,
        page: 1,
        page_size: 20,
      })),
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext())),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '选择题目 · 批量处理' }))

    const queue = await screen.findByRole('region', { name: '审核队列' })
    await waitFor(() => expect(queue.querySelector('.katex')).toBeInTheDocument())
    expect(screen.getByText('暂无题干')).toBeInTheDocument()
  })
})
