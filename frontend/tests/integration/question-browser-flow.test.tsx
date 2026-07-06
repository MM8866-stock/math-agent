import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import QuestionsPage from '@/app/questions/page'
import { getQuestionDetail, searchQuestions } from '@/lib/api'
import { server } from '../msw/server'

describe('Question browser integration', () => {
  it('loads the question list and enriches it with full database details', async () => {
    const result = await searchQuestions({ q: '集合', subject: 'math', page_size: 100 })
    expect(result.total).toBe(1)

    const detail = await getQuestionDetail(result.items[0].question_id)
    expect(detail.options_json?.A).toBe('{2,3}')
    expect(detail.solution_text).toContain('故选 A')
    expect(detail.source_pages?.[0]).toMatchObject({ page_no: 1 })
    expect(detail.version).toBe(3)
  })



  it('escapes fallback stem text while rendering search highlights', async () => {
    server.use(
      http.get('http://127.0.0.1:8000/api/v1/questions/search', () => HttpResponse.json({
        total: 1,
        page: 1,
        page_size: 20,
        items: [
          {
            question_id: 'q-xss',
            question_type: 'choice',
            stem_text: '<img onerror=alert(1)>集合',
            stem_highlight: null,
            answer_text: 'A',
            source_file_id: 'file-xss',
            subject: 'math',
            stage: 'high_school',
            grade: '10',
            license_type: 'self',
            created_at: '2024-01-01T00:00:00Z',
          },
        ],
      })),
      http.get('http://127.0.0.1:8000/api/v1/questions/:questionId', () => HttpResponse.json({
        question_id: 'q-xss',
        question_type: 'choice',
        stem_text: '<img onerror=alert(1)>集合',
        answer_text: 'A',
        source_file_id: 'file-xss',
        subject: 'math',
        stage: 'high_school',
        grade: '10',
        license_type: 'self',
        options_json: {},
        figures: [],
        formulas: [],
        quality_status: 'published',
        version: 1,
        created_at: '2024-01-01T00:00:00Z',
        updated_at: '2024-01-02T00:00:00Z',
      })),
    )

    const user = userEvent.setup()
    const { container } = render(<QuestionsPage />)

    await waitFor(() => expect(screen.getByText('共 1 条结果')).toBeInTheDocument())
    await user.type(screen.getByPlaceholderText('搜索关键词...'), '集合')
    await user.click(screen.getByRole('button', { name: '搜索' }))

    expect(await screen.findByText('<img onerror=alert(1)>')).toBeInTheDocument()
    expect(screen.getByText('集合', { selector: 'mark' })).toBeInTheDocument()
    expect(container.querySelector('img')).toBeNull()
  })

  it('renders filters, card/table switching, expandable metadata, and sticky detail content', async () => {
    const user = userEvent.setup()
    render(<QuestionsPage />)

    expect(await screen.findByText('题库浏览')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByText('共 1 条结果')).toBeInTheDocument())

    expect(screen.getByText('当前结果')).toBeInTheDocument()
    expect(screen.getByText('题型分布')).toBeInTheDocument()
    expect(screen.getByText('完整详情面板')).toBeInTheDocument()
    expect(await screen.findByText('选项')).toBeInTheDocument()
    expect(screen.getByText('{2,3}')).toBeInTheDocument()
    expect(await screen.findByText(/figure-001\.png/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '加载来源历史' }))
    expect(await screen.findByText(/组卷网测试卷 v1/)).toBeInTheDocument()
    expect(screen.getByText(/组卷网测试卷 v2/)).toBeInTheDocument()
    expect(screen.getByText('v2 · 第 1 题')).toBeInTheDocument()
    expect(screen.getByText('当前来源')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '展开选项/解析/来源' }))
    expect(screen.getByText('审计')).toBeInTheDocument()
    expect(screen.getByText(/版本 3/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '表格视图' }))
    const table = screen.getByRole('table')
    expect(within(table).getByText('版本')).toBeInTheDocument()
    expect(within(table).getAllByText('3').length).toBeGreaterThan(0)

    await user.type(screen.getByPlaceholderText('搜索关键词...'), '集合')
    await user.selectOptions(screen.getByDisplayValue('全部题型'), 'choice')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(screen.getByText('共 1 条结果')).toBeInTheDocument())
  })

  it('escapes fallback stem highlights when API does not return highlighted HTML', async () => {
    const maliciousStem = '<img src=x onerror=alert(1)>集合'
    server.use(
      http.get('http://127.0.0.1:8000/api/v1/questions/search', () => HttpResponse.json({
        total: 1,
        page: 1,
        page_size: 20,
        items: [{
          question_id: 'q-xss',
          question_type: 'choice',
          stem_text: maliciousStem,
          stem_highlight: null,
          answer_text: 'A',
          source_file_id: 'file-xss',
          subject: 'math',
          stage: 'high_school',
          grade: '10',
          license_type: 'cc-by-4.0',
          created_at: '2024-01-01T00:00:00Z',
        }],
      })),
      http.get('http://127.0.0.1:8000/api/v1/questions/q-xss', () => HttpResponse.json({
        question_id: 'q-xss',
        question_type: 'choice',
        stem_text: maliciousStem,
        stem_highlight: null,
        answer_text: 'A',
        source_file_id: 'file-xss',
        subject: 'math',
        stage: 'high_school',
        grade: '10',
        license_type: 'cc-by-4.0',
        created_at: '2024-01-01T00:00:00Z',
        updated_at: '2024-01-02T00:00:00Z',
        options_json: {},
        solution_text: '',
        source_draft_id: 'draft-xss',
        source_pages: [],
        source_bbox: null,
        figures: [],
        formulas: [],
        quality_status: 'published',
        created_by: null,
        approved_by: null,
        approved_at: null,
        version: 1,
      })),
    )

    const { container } = render(<QuestionsPage />)

    await waitFor(() => expect(screen.getByText('共 1 条结果')).toBeInTheDocument())
    expect(container.querySelector('img')).toBeNull()
    expect(screen.getByText('集合')).toBeInTheDocument()
    expect(container.textContent).toContain('<img src=x')
    expect(container.textContent).toContain('集合')
  })

  it('uses the latest quick filter values when searching immediately', async () => {
    const requestedParams: URLSearchParams[] = []
    server.use(
      http.get('http://127.0.0.1:8000/api/v1/questions/search', ({ request }) => {
        requestedParams.push(new URL(request.url).searchParams)
        return HttpResponse.json({
          total: 1,
          page: 1,
          page_size: 20,
          items: [mockQuestionSummaryForQuickFilter],
        })
      }),
      http.get('http://127.0.0.1:8000/api/v1/questions/:questionId', () =>
        HttpResponse.json(mockQuestionDetailForQuickFilter),
      ),
    )

    render(<QuestionsPage />)
    await waitFor(() => expect(requestedParams.length).toBeGreaterThan(0))

    await userEvent.click(screen.getByRole('button', { name: '只看缺答案' }))

    await waitFor(() => {
      expect(requestedParams.at(-1)?.get('has_answer')).toBe('false')
    })
  })

})

const mockQuestionSummaryForQuickFilter = {
  question_id: 'q-no-answer',
  question_type: 'subjective',
  stem_text: '求证命题成立。',
  stem_highlight: null,
  answer_text: null,
  source_file_id: 'file-filter',
  subject: 'math',
  stage: 'senior',
  grade: '高一',
  license_type: 'self',
  created_at: '2024-01-03T00:00:00Z',
}

const mockQuestionDetailForQuickFilter = {
  ...mockQuestionSummaryForQuickFilter,
  options_json: {},
  solution_text: '',
  source_draft_id: 'draft-filter',
  source_pages: [],
  source_bbox: null,
  figures: [],
  formulas: [],
  quality_status: 'published',
  created_by: null,
  approved_by: null,
  approved_at: null,
  version: 1,
  updated_at: '2024-01-03T00:00:00Z',
}
