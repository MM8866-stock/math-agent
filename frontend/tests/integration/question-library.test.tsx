// 模块职责：前端自动化测试（frontend/tests/integration/question-library.test.tsx）。

import { screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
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

/**
 * 等待列表真正就绪：region 现在始终渲染，必须等 aria-busy 落地后才能交互或断言行内容。
 */
async function waitForListReady(name: '试卷列表' | '题目列表' = '试卷列表') {
  const list = await screen.findByRole('region', { name })
  await waitFor(() => expect(list).toHaveAttribute('aria-busy', 'false'))
  return list
}

/** 排序改为字段按钮：桌面列头与小屏列表顶端渲染同名按钮。 */
function sortFieldButton(label: '名称' | '入库时间') {
  return screen.getByRole('button', { name: new RegExp(label) })
}

/** 点击字段按钮触发排序。 */
async function clickSortField(user: ReturnType<typeof userEvent.setup>, label: '名称' | '入库时间') {
  await user.click(sortFieldButton(label))
}

/** 读取字段按钮的可访问名，其中同时承载当前方向与下一方向。 */
function sortState(label: '名称' | '入库时间') {
  const name = sortFieldButton(label).getAttribute('aria-label') || ''
  const current = /当前升序/.test(name) ? 'asc' : /当前降序/.test(name) ? 'desc' : 'none'
  const next = /点击按升序排序/.test(name) ? 'asc' : /点击按降序排序/.test(name) ? 'desc' : null
  return { current, next }
}

/** 当前方向；字段未激活时返回 none。 */
function sortDirection(label: '名称' | '入库时间') {
  return sortState(label).current
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/questions`, () => HttpResponse.json(pageOf([question]))),
    http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json(question)),
    http.get(`${BASE}/questions/:questionId/metadata`, () => HttpResponse.json({
      detail: { code: 'METADATA_CONFIG_DISABLED', message: '元数据分析功能尚未开启' },
    }, { status: 409 })),
    http.get(`${BASE}/questions/:questionId/processing`, () => HttpResponse.json({
      detail: { code: 'PROCESSING_CONFIG_DISABLED', message: '题目初加工尚未开启' },
    }, { status: 409 })),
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
  it('renders one compact row with type, quality, citations and Shanghai entry time', async () => {
    render(<QuestionLibrary />)

    const list = await waitForListReady('题目列表')
    expect(within(list).getByText('已知集合 A…')).toBeVisible()
    expect(within(list).getByRole('button', { name: '复制题目 10231 题干' })).toBeVisible()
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

    const list = await waitForListReady('题目列表')
    expect(list.querySelector('.katex')).not.toBeNull()
    expect(container.querySelector('annotation')?.textContent).toBe('x^2+1')
  })

  it('lists every source paper title without any provider channel label', async () => {
    render(<QuestionLibrary />)

    const list = await waitForListReady('题目列表')
    expect(list).toHaveTextContent('2026年徐汇期末')
    // 多来源仍可展开查看其余来源。
    const more = within(list).getByText(/另有 1 个来源/)
    expect(more).toBeVisible()
    // 题目来源不再显示渠道标签。
    expect(list).not.toHaveTextContent('组卷网')
    expect(list).not.toHaveTextContent('PDF 上传')
  })

  it('shows the full source paper title without clamping or truncation', async () => {
    const longPaperTitle = `2026年上海市徐汇区高三数学期末质量抽查试卷${'（含详细解析版）'.repeat(12)}`
    server.use(
      http.get(`${BASE}/questions`, () =>
        HttpResponse.json(pageOf([{
          ...question,
          sources: [{ paper_id: 'paper-1', paper_title: longPaperTitle, source_provider: 'zjw' }],
        }])),
      ),
    )
    render(<QuestionLibrary />)

    const list = await waitForListReady('题目列表')
    // 完整试卷名必须出现在文本中，且不能带截断样式。
    const source = within(list).getByText(longPaperTitle)
    expect(source).toBeVisible()
    expect(source.className).not.toMatch(/line-clamp|truncate/)
    expect(source.className).toMatch(/break-words|overflow-wrap|anywhere/)
  })

  it('falls back visibly when a question has no source paper', async () => {
    server.use(
      http.get(`${BASE}/questions`, () =>
        HttpResponse.json(pageOf([{ ...question, sources: [], paper_count: 0 }])),
      ),
    )
    render(<QuestionLibrary />)

    const list = await waitForListReady('题目列表')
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

    const list = await waitForListReady('题目列表')
    expect(list).toHaveTextContent('—')
  })

  it('requests the default created_at desc sort on the first load', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    render(<QuestionLibrary />)

    await waitForListReady('题目列表')
    expect(requests[0].get('sort_by')).toBe('created_at')
    expect(requests[0].get('sort_order')).toBe('desc')
    expect(requests[0].get('page')).toBe('1')
  })

  it('exposes the current and next direction of both sort fields accessibly', async () => {
    trackListRequests(() => pageOf([question]))
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    expect(sortDirection('入库时间')).toBe('desc')
    expect(sortState('入库时间').next).toBe('asc')
    expect(sortState('名称').current).toBe('none')
    expect(sortState('名称').next).toBe('asc')
  })

  it('switches field with the documented default direction and toggles on repeat clicks', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    await clickSortField(user, '名称')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('asc')
    expect(requests[requests.length - 1].get('page')).toBe('1')
    expect(sortDirection('名称')).toBe('asc')

    await clickSortField(user, '名称')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_order')).toBe('desc'))
    expect(sortDirection('名称')).toBe('desc')

    await clickSortField(user, '入库时间')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('created_at'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('desc')
    expect(requests[requests.length - 1].get('page')).toBe('1')

    await clickSortField(user, '入库时间')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_order')).toBe('asc'))
  })

  it('activates sorting from the keyboard with Enter and Space', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    sortFieldButton('名称').focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('asc')

    sortFieldButton('入库时间').focus()
    await user.keyboard(' ')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('created_at'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('desc')
  })

  it('keeps the applied type and quality filters when paging', async () => {
    const requests = trackListRequests((params) => {
      const page = Number(params.get('page') || '1')
      return pageOf([{ ...question, id: `q-${page}`, stem_text: page === 1 ? question.stem_text : '第 21 道题' }], 21, page)
    })
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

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
    await waitForListReady('题目列表')

    await user.type(screen.getByLabelText('题干、知识与方法'), '尚未提交')
    await clickSortField(user, '名称')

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
    await waitForListReady('题目列表')

    await clickSortField(user, '名称')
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
    expect(sortFieldButton('入库时间')).toBeDisabled()
    expect(sortFieldButton('名称')).toBeDisabled()
    expect(screen.getByLabelText('题干、知识与方法')).toBeDisabled()
    await user.click(sortFieldButton('名称'))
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

    const list = await waitForListReady('题目列表')
    expect(within(list).getByText('已知集合 A…')).toBeVisible()
    expect(within(list).queryByRole('heading', { name: '#10231' })).not.toBeInTheDocument()
  })

  it('uses a generic detail title without exposing the database number', async () => {
    render(<QuestionDetail questionId="q-1" />)

    expect(await screen.findByRole('heading', { name: '题目详情' })).toBeVisible()
    expect(screen.queryByText('题目编号 10231')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '复制题目编号' })).not.toBeInTheDocument()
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

  it('shows answer and solution provenance from the backend, and infers nothing when absent', async () => {
    server.use(
      http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json({
        ...question,
        answer_text: 'A',
        solution_text: '解析正文',
        content_provenance: {
          answer: { source: 'ai_generated', content_hash: 'a'.repeat(64), model_name: 'review-model' },
          solution: { source: 'human', content_hash: 'b'.repeat(64) },
        },
      })),
    )
    const user = userEvent.setup()
    render(<QuestionDetail questionId="q-1" />)

    await user.click(await screen.findByRole('button', { name: /展开答案与解析|答案与解析/ }))
    expect(await screen.findByText('AI 自动生成')).toBeVisible()
    expect(screen.getByText('人工编辑')).toBeVisible()
    expect(screen.queryByText('原文识别')).not.toBeInTheDocument()
  })

  it('does not fabricate provenance when the backend has no record', async () => {
    server.use(
      http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json({
        ...question, answer_text: 'A', solution_text: '解析正文', content_provenance: null,
      })),
    )
    const user = userEvent.setup()
    render(<QuestionDetail questionId="q-1" />)

    await user.click(await screen.findByRole('button', { name: /展开答案与解析|答案与解析/ }))
    expect(await screen.findByText('解析正文')).toBeVisible()
    for (const label of ['原文识别', 'AI 自动生成', '人工编辑', '未保存修改']) {
      expect(screen.queryByText(label)).not.toBeInTheDocument()
    }
  })
})
