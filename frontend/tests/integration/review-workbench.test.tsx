import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const reviewItem = {
  id: 'candidate-1',
  review_route: 'required',
  status: 'review_required',
  question_type: 'choice',
  stem_text: '已知集合 A…',
  question_no: '12',
  paper_id: 'paper-1',
  paper_title: '2026年徐汇期末',
  question_id: null,
  quality_status: null,
  version: 1,
}
const reviewContext = {
  candidate: {
    id: 'candidate-1',
    status: 'review_required',
    question_type: 'choice',
    stem_text: '已知集合 A…',
    options_json: { A: '1', B: '2' },
    answer_text: 'A',
    solution_text: '解析正文',
    formulas: null,
    figures: null,
    content_fingerprint: 'a'.repeat(64),
    embedding_status: 'ready',
    version: 1,
    hard_gate_failed: true,
    duplicate_of_question_id: null,
    question_no: '12',
    page_range: { start: 1, end: 1 },
    markdown_span: { start: 0, end: 20 },
    block_ids: ['block-1'],
    split_evidence: {
      content_markdown: '## 12\n已知集合 A…',
      hard_gate_reasons: ['missing_figure_reference'],
    },
    duplicate_evidence: null,
  },
  paper: {
    id: 'paper-1',
    paper_title: '2026年徐汇期末',
    standard_file_id: null,
  },
  formal_question: null,
  source: {
    page_range: { start: 1, end: 1 },
    markdown_span: { start: 0, end: 20 },
    block_ids: ['block-1'],
  },
  relation_id: null,
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/reviews`, () =>
      HttpResponse.json({ items: [reviewItem], total: 1, page: 1, page_size: 20 }),
    ),
    http.get(`${BASE}/question-candidates/:candidateId/review-context`, () =>
      HttpResponse.json(reviewContext),
    ),
  )
})

describe('review workbench', () => {
  it('renders three columns and keeps answer and solution collapsed', async () => {
    render(<ReviewWorkbench />)

    expect(await screen.findByLabelText('审核队列')).toBeVisible()
    expect(screen.getByLabelText('来源对照')).toBeVisible()
    expect(screen.getByLabelText('候选题编辑')).toBeVisible()
    expect(screen.queryByText('解析正文')).not.toBeInTheDocument()
  })

  it('prompts before leaving a dirty candidate', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    await user.type(await screen.findByLabelText('题干'), '修改')
    await user.click(screen.getByRole('button', { name: '下一题' }))

    expect(screen.getByText('当前修改尚未保存')).toBeVisible()
    expect(screen.getByRole('button', { name: '保存并继续' })).toBeVisible()
    expect(screen.getByRole('button', { name: '放弃修改' })).toBeVisible()
  })
})
