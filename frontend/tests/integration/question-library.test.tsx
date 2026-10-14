// 模块职责：前端自动化测试（frontend/tests/integration/question-library.test.tsx）。

import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse, type JsonBodyType } from 'msw'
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
  sources: [
    { paper_id: 'paper-1', paper_title: '2026年徐汇期末', source_provider: 'zjw' },
    { paper_id: 'paper-2', paper_title: '常用逻辑用语讲义', source_provider: 'local_upload' },
  ],
}

/** 记录题目列表请求的查询参数，供排序与筛选契约断言使用。 */
function trackListRequests(respond: (params: URLSearchParams) => HttpResponse<JsonBodyType> | JsonBodyType) {
  const requests: URLSearchParams[] = []
  server.use(
    http.get(`${BASE}/questions`, ({ request }) => {
      const params = new URL(request.url).searchParams
      requests.push(params)
      const body = respond(params)
      return body instanceof HttpResponse ? body : HttpResponse.json(body)
    }),
  )
  return requests
}

/** 题目列表请求的统一返回体。 */
function pageOf(items: unknown[], total = items.length, page = 1): Record<string, unknown> {
  return { items, total, page, page_size: 20 }
}

/** 按选项值选择排序，避免依赖选项文案。 */
async function selectSort(user: ReturnType<typeof userEvent.setup>, value: string) {
  await user.selectOptions(sortSelect(), value)
}

/** 找到排序下拉框；两库的排序控件都以「排序」为可访问名。 */
function sortSelect() {
  return screen.getByRole('combobox', { name: /排序/ })
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/questions`, () => HttpResponse.json(pageOf([question]))),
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

describe('question library listing', () => {
  it('renders one compact row with number, type, quality, citations and Shanghai entry time', async () => {
    render(<QuestionLibrary />)

    const list = await screen.findByRole('region', { name: '题目列表' })
    expect(within(list).getByText('已知集合 A…')).toBeVisible()
    expect(list).toHaveTextContent('10231')
    expect(list).toHaveTextContent('选择题')
    expect(list).toHaveTextContent('已入库')
    expect(list).toHaveTextContent('2 张试卷引用')
    // created_at 是 UTC 零点，上海时间应为同日 08:00。
    expect(list.textContent).toContain('08:00')
  })

  it('keeps the mathematical stem summary in the row', async () => {
    server.use(
      http.get(`${BASE}/questions`, () =>
        HttpResponse.json(pageOf([{ ...question, stem_text: '求 $x^2+1$ 的值。' }])),
      ),
    )
    const { container } = render(<QuestionLibrary />)

    const list = await screen.findByRole('region', { name: '题目列表' })
    expect(list.querySelector('.katex')).not.toBeNull()
    expect(container.querySelector('annotation')?.textContent).toBe('x^2+1')
  })

  it('lists every source paper with its own provider for a shared question', async () => {
    render(<QuestionLibrary />)

    const list = await screen.findByRole('region', { name: '题目列表' })
    expect(list).toHaveTextContent('2026年徐汇期末')
    expect(list).toHaveTextContent('常用逻辑用语讲义')
    expect(list).toHaveTextContent('组卷网')
    expect(list).toHaveTextContent('PDF 上传')
  })

  it('falls back visibly when a question has no source paper', async () => {
    server.use(
      http.get(`${BASE}/questions`, () =>
        HttpResponse.json(pageOf([{ ...question, sources: [], paper_count: 0 }])),
      ),
    )
    render(<QuestionLibrary />)

    const list = await screen.findByRole('region', { name: '题目列表' })
    expect(list).toHaveTextContent(/—|无来源/)
    expect(list.textContent).not.toMatch(/undefined|null/)
  })

  it('shows a dash for an invalid entry time', async () => {
    server.use(
      http.get(`${BASE}/questions`, () =>
        HttpResponse.json(pageOf([{ ...question, created_at: 'not-a-date' }])),
      ),
    )
    render(<QuestionLibrary />)

    const list = await screen.findByRole('region', { name: '题目列表' })
    expect(list).toHaveTextContent('—')
  })

  it('requests the default created_at desc sort on the first load', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    render(<QuestionLibrary />)

    await screen.findByRole('region', { name: '题目列表' })
    expect(requests[0].get('sort_by')).toBe('created_at')
    expect(requests[0].get('sort_order')).toBe('desc')
    expect(requests[0].get('page')).toBe('1')
  })

  it('explains that the name sort uses the stem text', async () => {
    render(<QuestionLibrary />)
    await screen.findByRole('region', { name: '题目列表' })

    // 名称排序对应后端的 stem_text，界面上必须说明，避免被理解成题号或编号。
    expect(screen.getByText(/名称按题干文本排序/)).toBeVisible()
  })

  it('maps the four sort options to the fixed sort_by/sort_order contract', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await screen.findByRole('region', { name: '题目列表' })

    const select = sortSelect()
    expect(within(select).getAllByRole('option')).toHaveLength(4)

    const combos = new Set<string>()
    for (const option of within(select).getAllByRole('option')) {
      const before = requests.length
      await user.selectOptions(select, option)
      await waitFor(() => expect(requests.length).toBeGreaterThan(before))
      const params = requests[requests.length - 1]
      combos.add(`${params.get('sort_by')}:${params.get('sort_order')}`)
      expect(params.get('page')).toBe('1')
    }
    expect(combos).toEqual(new Set(['created_at:desc', 'created_at:asc', 'name:asc', 'name:desc']))
  })

  it('keeps the applied type and quality filters when paging', async () => {
    const requests = trackListRequests((params) => {
      const page = Number(params.get('page') || '1')
      return pageOf([{ ...question, id: `q-${page}`, stem_text: page === 1 ? question.stem_text : '第 21 道题' }], 21, page)
    })
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await screen.findByRole('region', { name: '题目列表' })

    await user.selectOptions(screen.getByLabelText('题型'), 'fill_blank')
    await user.selectOptions(screen.getByLabelText('状态'), 'provisional')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[requests.length - 1].get('question_type')).toBe('fill_blank'))

    await user.click(screen.getByRole('button', { name: '下一页' }))

    await screen.findByText('第 21 道题')
    const params = requests[requests.length - 1]
    expect(params.get('page')).toBe('2')
    expect(params.get('question_type')).toBe('fill_blank')
    expect(params.get('quality_status')).toBe('provisional')
  })

  it('does not send an unsubmitted search draft when only the sort changes', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await screen.findByRole('region', { name: '题目列表' })

    await user.type(screen.getByLabelText('题干或题目编号'), '尚未提交')
    await selectSort(user, 'name:asc')

    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    expect(requests[requests.length - 1].get('q')).toBeNull()
  })

  it('retries the corrected page after deleting the last question of the last page and failing to refresh', async () => {
    let failRefresh = false
    let items = Array.from({ length: 21 }, (_, index) => ({
      ...question,
      id: `q-${index + 1}`,
      question_number: 10231 + index,
      stem_text: `第 ${index + 1} 道题`,
    }))
    const requests = trackListRequests((params) => {
      if (failRefresh) {
        return HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'refresh failed' } }, { status: 500 })
      }
      const page = Number(params.get('page') || '1')
      return pageOf(items.slice((page - 1) * 20, page * 20), items.length, page)
    })
    server.use(
      http.delete(`${BASE}/questions/:questionId`, ({ params }) => {
        items = items.filter((item) => item.id !== String(params.questionId))
        return HttpResponse.json({ detached_papers: 1, paper_ids: ['paper-1'] })
      }),
    )
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await screen.findByText('第 1 道题')

    await user.click(screen.getByRole('button', { name: '下一页' }))
    await screen.findByText('第 21 道题')
    failRefresh = true
    await user.click(screen.getByRole('button', { name: '删除题目 10251' }))
    await user.click(screen.getByRole('button', { name: '确认删除题目' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('列表未更新')
    expect(screen.queryByText('第 21 道题')).not.toBeInTheDocument()

    failRefresh = false
    await user.click(screen.getByRole('button', { name: '重试当前列表' }))

    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    expect(requests[requests.length - 1].get('page')).toBe('1')
    expect(screen.getByText('第 1 道题')).toBeVisible()
  })

  it('keeps the applied sort and data and allows retrying after a failed request', async () => {
    let fail = false
    const requests = trackListRequests(() => (fail
      ? HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'list failed' } }, { status: 500 })
      : pageOf([question])))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await screen.findByRole('region', { name: '题目列表' })

    await selectSort(user, 'name:asc')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))

    fail = true
    await user.click(screen.getByRole('button', { name: '搜索' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('列表未更新')
    // 失败后已应用的数据与排序都保留，且能重试。
    expect(screen.getByText('已知集合 A…')).toBeVisible()

    fail = false
    await user.click(screen.getByRole('button', { name: '重试当前列表' }))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    expect(requests[requests.length - 1].get('sort_by')).toBe('name')
  })

  it('never issues a second list request while one is pending, so a late response cannot overwrite a newer one', async () => {
    const gate = Promise.withResolvers<void>()
    const requests: URLSearchParams[] = []
    server.use(
      http.get(`${BASE}/questions`, async ({ request }) => {
        requests.push(new URL(request.url).searchParams)
        await gate.promise
        return HttpResponse.json(pageOf([question]))
      }),
    )
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitFor(() => expect(requests).toHaveLength(1))

    expect(screen.getByRole('button', { name: /搜索/ })).toBeDisabled()
    expect(sortSelect()).toBeDisabled()
    expect(screen.getByLabelText('题干或题目编号')).toBeDisabled()
    await user.click(sortSelect())
    await user.click(screen.getByRole('button', { name: /搜索/ }))
    expect(requests).toHaveLength(1)

    gate.resolve()
    expect(await screen.findByText('已知集合 A…')).toBeVisible()
    expect(requests).toHaveLength(1)
  })
})

describe('question library and detail', () => {
  it('does not use the business number as the row title', async () => {
    render(<QuestionLibrary />)

    const list = await screen.findByRole('region', { name: '题目列表' })
    expect(within(list).getByText('已知集合 A…')).toBeVisible()
    expect(within(list).queryByRole('heading', { name: '#10231' })).not.toBeInTheDocument()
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
        return HttpResponse.json(pageOf([page === 1 ? question : secondQuestion], 21, page))
      }),
    )
    const user = userEvent.setup()
    render(<QuestionLibrary />)

    await screen.findByText('已知集合 A…')
    await user.click(screen.getByRole('button', { name: '下一页' }))

    expect(await screen.findByText('第 21 道题')).toBeVisible()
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
