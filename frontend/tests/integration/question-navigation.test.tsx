// 模块职责：前端自动化测试（frontend/tests/integration/question-navigation.test.tsx）。

import { screen, waitFor } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import QuestionPage from '@/app/questions/[questionId]/page'
import type { QuestionDto, QuestionPaperDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const question: QuestionDto = {
  id: 'q-1',
  question_number: 10231,
  question_type: 'choice',
  stem_text: '已知集合 A，求其子集。',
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
const sourcePaper: QuestionPaperDto = {
  paper_id: 'paper-1',
  paper_title: '2026年徐汇期末',
  source_order: 1,
  question_no: '12',
  source_citation: '2026年徐汇期末',
  exam_year: 2026,
  region: '徐汇',
  exam_type: '期末',
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/questions/:questionId/processing`, () => HttpResponse.json({
      detail: { code: 'PROCESSING_CONFIG_DISABLED', message: '初加工功能尚未开启' },
    }, { status: 409 })),
    http.get(`${BASE}/questions/:questionId/metadata`, () => HttpResponse.json({
      detail: { code: 'METADATA_CONFIG_DISABLED', message: '元数据分析功能尚未开启' },
    }, { status: 409 })),
    http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json(question)),
    http.get(`${BASE}/questions/:questionId/papers`, () => HttpResponse.json({
      items: [
        { ...sourcePaper, paper_id: 'paper-other', paper_title: '另一张试卷' },
        sourcePaper,
      ],
    })),
    http.get(`${BASE}/questions/:questionId/duplicate-candidates`, () =>
      HttpResponse.json({ items: [] }),
    ),
  )
})

async function renderQuestionPage(fromPaper?: string | string[], sourceOrder?: string | string[]) {
  const page = await QuestionPage({
    params: Promise.resolve({ questionId: 'q-1' }),
    searchParams: Promise.resolve({ fromPaper, sourceOrder }),
  })
  return render(page)
}

describe('question parent navigation', () => {
  it('returns to the exact source paper and order from the URL, not the first paper reference', async () => {
    await renderQuestionPage('paper-1')

    const back = await screen.findByRole('link', { name: /返回试卷/ })
    expect(back).toHaveAttribute('href', '/papers/paper-1?order=1')
    expect(back).toHaveTextContent('2026年徐汇期末')
    expect(screen.queryByRole('link', { name: /返回题目库/ })).not.toBeInTheDocument()
  })

  it('uses sourceOrder when the same paper references the question at multiple positions', async () => {
    server.use(
      http.get(`${BASE}/questions/:questionId/papers`, () => HttpResponse.json({
        items: [
          sourcePaper,
          { ...sourcePaper, source_order: 5, question_no: '16' },
        ],
      })),
    )
    await renderQuestionPage('paper-1', '5')

    expect(await screen.findByRole('link', { name: /返回试卷/ })).toHaveAttribute('href', '/papers/paper-1?order=5')
  })

  it.each([
    { fromPaper: undefined },
    { fromPaper: '' },
    { fromPaper: ['paper-1', 'paper-other'] },
  ])(
    'returns to the question library when the source is absent or ambiguous: $fromPaper',
    async ({ fromPaper }) => {
      await renderQuestionPage(fromPaper)

      expect(await screen.findByRole('link', { name: /返回题目库/ })).toHaveAttribute('href', '/questions')
      expect(screen.queryByRole('link', { name: /返回试卷/ })).not.toBeInTheDocument()
    },
  )

  it('keeps the source return after the question has been deleted', async () => {
    server.use(
      http.delete(`${BASE}/questions/q-1`, () =>
        HttpResponse.json({ detached_papers: 2, paper_ids: ['paper-other', 'paper-1'] }),
      ),
    )
    const user = userEvent.setup()
    await renderQuestionPage('paper-1')

    await user.click(await screen.findByRole('button', { name: '更多操作' }))
    await user.click(screen.getByRole('button', { name: '删除题目' }))
    await user.click(screen.getByRole('button', { name: '确认删除题目' }))

    expect(await screen.findByRole('heading', { name: '题目已删除' })).toBeVisible()
    expect(screen.getByRole('link', { name: /返回试卷/ })).toHaveAttribute('href', '/papers/paper-1?order=1')
  })

  it('keeps the source return when question loading fails', async () => {
    server.use(
      http.get(`${BASE}/questions/q-1`, () => HttpResponse.json({
        error: { code: 'RESOURCE_NOT_FOUND', message: 'Question not found', request_id: 'missing-question' },
      }, { status: 404 })),
    )
    await renderQuestionPage('paper-1')

    expect(await screen.findByRole('alert')).toBeVisible()
    expect(screen.getByRole('link', { name: /返回试卷/ })).toHaveAttribute('href', '/papers/paper-1')
  })

  it('encodes the source as a local paper identifier, never an external return URL', async () => {
    await renderQuestionPage('https://example.com/other')

    expect(await screen.findByRole('link', { name: /返回试卷/ })).toHaveAttribute(
      'href',
      '/papers/https%3A%2F%2Fexample.com%2Fother',
    )
  })

  it('opens only the deep-linked solution view from the URL', async () => {
    const paths: string[] = []
    const observe = ({ request }: { request: Request }) => paths.push(new URL(request.url).pathname)
    server.events.on('request:start', observe)
    try {
      server.use(http.get(`${BASE}/questions/:questionId/solution-sources`, () =>
        HttpResponse.json({ has_zjw_annotated_source: false, items: [] })))
      const view = render(await QuestionPage({
        params: Promise.resolve({ questionId: 'q-1' }),
        searchParams: Promise.resolve({ solutionView: 'ai' }),
      }))
      expect(await screen.findByRole('button', { name: 'AI 解答' })).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByRole('button', { name: /原卷解析|题库解析/ })).toHaveAttribute('aria-pressed', 'false')
      expect(await screen.findByRole('region', { name: 'AI 解答内容' })).toBeVisible()
      expect(paths.some((path) => path.endsWith('/solution-sources'))).toBe(false)
      view.unmount()
      paths.length = 0

      render(await QuestionPage({
        params: Promise.resolve({ questionId: 'q-1' }),
        searchParams: Promise.resolve({ solutionView: 'original' }),
      }))
      expect(await screen.findByRole('button', { name: /原卷解析|题库解析/ })).toHaveAttribute('aria-pressed', 'true')
      expect(await screen.findByRole('region', { name: '其他解答' })).toHaveTextContent('解析正文')
      expect(paths.some((path) => path.endsWith('/solution-sources'))).toBe(true)
      // 初始读取一次处理状态用于互斥与状态展示，深链到原解析也不会重复读取。
      await waitFor(() => expect(paths.filter((path) => path.endsWith('/processing'))).toHaveLength(1))
    } finally {
      server.events.removeListener('request:start', observe)
    }
  })

  it('defaults to the AI solution view when solutionView is omitted', async () => {
    render(await QuestionPage({
      params: Promise.resolve({ questionId: 'q-1' }),
      searchParams: Promise.resolve({}),
    }))
    expect(await screen.findByRole('button', { name: 'AI 解答' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: /原卷解析|题库解析/ })).toHaveAttribute('aria-pressed', 'false')
    expect(await screen.findByRole('region', { name: 'AI 解答内容' })).toBeVisible()
  })

  it('defaults to AI when the URL value is unknown', async () => {
    render(await QuestionPage({
      params: Promise.resolve({ questionId: 'q-1' }),
      searchParams: Promise.resolve({ solutionView: 'bogus' }),
    }))
    expect(await screen.findByRole('button', { name: /原卷解析|题库解析/ })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('button', { name: 'AI 解答' })).toHaveAttribute('aria-pressed', 'true')
    expect(await screen.findByRole('region', { name: 'AI 解答内容' })).toBeVisible()
  })
})
