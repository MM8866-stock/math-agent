import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import QuestionsPage from '@/app/questions/page'
import { getQuestionDetail, searchQuestions } from '@/lib/api'
import { server } from '../msw/server'

const API_BASE = 'http://localhost:8000/api/v1'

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

  it('renders filters, card/table switching, expandable metadata, and sticky detail content', async () => {
    const user = userEvent.setup()
    render(<QuestionsPage />)

    expect(await screen.findByText('题库浏览')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByText('共 1 条结果；已加载 1 条详情')).toBeInTheDocument())

    expect(screen.getByText('当前结果')).toBeInTheDocument()
    expect(screen.getByText('题型分布')).toBeInTheDocument()
    expect(screen.getByText('完整详情面板')).toBeInTheDocument()
    expect(screen.getByText('选项 JSON')).toBeInTheDocument()
    expect(screen.getByText(/figure-001\.png/)).toBeInTheDocument()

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
    await waitFor(() => expect(screen.getByText('共 1 条结果；已加载 1 条详情')).toBeInTheDocument())
  })

  it('ignores untrusted backend highlight HTML and renders safe text only', async () => {
    server.use(
      http.get(`${API_BASE}/questions/search`, () => HttpResponse.json({
        total: 1,
        page: 1,
        page_size: 20,
        items: [
          {
            question_id: 'q-001',
            question_type: 'choice',
            stem_text: '安全题干：集合交集',
            stem_highlight: '<img src=x alt="xss-probe" />集合交集',
            answer_text: 'A',
            source_file_id: 'file-001',
            subject: 'math',
            stage: 'high_school',
            grade: '10',
            license_type: 'self',
            created_at: '2024-01-01T00:00:00Z',
          },
        ],
      })),
    )

    render(<QuestionsPage />)

    expect(await screen.findByText(/安全题干/)).toBeInTheDocument()
    expect(screen.queryByAltText('xss-probe')).not.toBeInTheDocument()
  })

})
