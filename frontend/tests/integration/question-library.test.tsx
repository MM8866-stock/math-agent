// 模块职责：前端自动化测试（frontend/tests/integration/question-library.test.tsx）。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { QuestionDetail } from '@/features/questions/QuestionDetail'
import { QuestionLibrary } from '@/features/questions/QuestionLibrary'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const question = {
  id: 'q-1',
  question_number: 10231,
  question_type: 'choice',
  stem_text: '已知集合 A…',
  quality_status: 'active',
  subject: 'math',
  stage: 'high_school',
  grade: 'grade_10',
  difficulty_score: null,
  difficulty_label: null,
  paper_count: 2,
  version: 3,
  created_at: '2026-07-12T00:00:00Z',
  updated_at: '2026-07-12T00:00:00Z',
  options_json: { A: '1', B: '2' },
  answer_text: 'A',
  solution_text: '解析正文',
  formulas: null,
  figures: null,
  content_fingerprint: 'a'.repeat(64),
  knowledge_points: [],
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/questions`, () =>
      HttpResponse.json({ items: [question], total: 1, page: 1, page_size: 20 }),
    ),
    http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json(question)),
    http.get(`${BASE}/questions/:questionId/papers`, () =>
      HttpResponse.json({
        items: [
          {
            paper_id: 'paper-1',
            paper_title: '2026年徐汇期末',
            source_order: 1,
            question_no: '12',
            source_citation: '2026年徐汇期末',
            exam_year: 2026,
            region: '徐汇',
            exam_type: '期末',
          },
        ],
      }),
    ),
    http.get(`${BASE}/questions/:questionId/duplicate-candidates`, () =>
      HttpResponse.json({ items: [] }),
    ),
  )
})

describe('question library and detail', () => {
  it('does not use the business number as the card title', async () => {
    render(<QuestionLibrary />)

    expect(await screen.findByRole('heading', { name: '已知集合 A…' })).toBeVisible()
    expect(screen.queryByRole('heading', { name: '#10231' })).not.toBeInTheDocument()
  })

  it('uses a generic detail title and exposes number as copyable metadata', async () => {
    render(<QuestionDetail questionId="q-1" />)

    expect(await screen.findByRole('heading', { name: '题目详情' })).toBeVisible()
    expect(screen.getByText('题目编号 10231')).toBeVisible()
    expect(screen.getByRole('button', { name: '复制题目编号' })).toBeVisible()
    expect(screen.queryByText('解析正文')).not.toBeInTheDocument()
  })

  it('shows the backend block reason when a referenced question cannot be deleted', async () => {
    server.use(
      http.delete(`${BASE}/questions/:questionId`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'RESOURCE_IN_USE',
              message: 'Question is referenced by papers',
              request_id: 'request-1',
            },
          },
          { status: 409 },
        ),
      ),
    )
    const user = userEvent.setup()
    render(<QuestionDetail questionId="q-1" />)

    await user.click(await screen.findByRole('button', { name: '删除题目' }))
    await user.click(screen.getByRole('button', { name: '确认删除题目' }))

    await waitFor(() =>
      expect(screen.getByText('该数据仍被其他内容引用，暂时不能删除。')).toBeVisible(),
    )
    expect(screen.queryByText('自动修复引用')).not.toBeInTheDocument()
  })

  it('loads later pages instead of stopping at the first twenty questions', async () => {
    const secondQuestion = { ...question, id: 'q-21', question_number: 10251, stem_text: '第 21 道题' }
    server.use(
      http.get(`${BASE}/questions`, ({ request }) => {
        const page = Number(new URL(request.url).searchParams.get('page') || '1')
        return HttpResponse.json({ items: [page === 1 ? question : secondQuestion], total: 21, page, page_size: 20 })
      }),
    )
    const user = userEvent.setup()
    render(<QuestionLibrary />)

    await screen.findByRole('heading', { name: '已知集合 A…' })
    await user.click(screen.getByRole('button', { name: '下一页' }))

    expect(await screen.findByRole('heading', { name: '第 21 道题' })).toBeVisible()
    expect(screen.getByText('第 2 / 2 页 · 共 21 条')).toBeVisible()
  })

  it('renders math and exposes figure evidence without printing raw JSON', async () => {
    server.use(
      http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json({
        ...question,
        stem_text: '求 $x^2+1$ 的值。',
        options_json: { A: '$1$', B: '$2$' },
        figures: [{ artifact_id: 'artifact-1', path: 'images/p1.png' }],
      })),
    )
    const { container } = render(<QuestionDetail questionId="q-1" />)

    await screen.findByRole('heading', { name: '题目详情' })
    expect(container.querySelector('.katex')).not.toBeNull()
    expect(container.querySelector('annotation')?.textContent).toBe('x^2+1')
    expect(screen.getByText('images/p1.png')).toBeVisible()
    expect(screen.getByRole('img', { name: '题图 images/p1.png' })).toHaveAttribute(
      'src',
      '/api/v1/questions/q-1/figures/artifact-1',
    )
    expect(screen.queryByText(/"artifact_id"/)).not.toBeInTheDocument()
  })

  it('labels a missing subject instead of presenting it as mathematics', async () => {
    server.use(
      http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json({ ...question, subject: null })),
    )
    render(<QuestionDetail questionId="q-1" />)

    expect(await screen.findByText('学科未填写')).toBeVisible()
  })
})
