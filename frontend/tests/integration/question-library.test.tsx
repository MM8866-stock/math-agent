// 模块职责：前端自动化测试（frontend/tests/integration/question-library.test.tsx）。

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse, type JsonBodyType } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { QuestionDetail } from '@/features/questions/QuestionDetail'
import QuestionPage from '@/app/questions/[questionId]/page'
import { QuestionLibrary } from '@/features/questions/QuestionLibrary'
import { previewB } from '../paper-composer-fixtures'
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

/** 排序改为字段按钮。 */
function sortFieldButton(label: '题干排序' | '最新') {
  return screen.getByRole('button', { name: label })
}

/** 点击字段按钮触发排序。 */
async function clickSortField(user: ReturnType<typeof userEvent.setup>, label: '题干排序' | '最新') {
  await user.click(sortFieldButton(label))
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/questions`, () => HttpResponse.json(pageOf([question]))),
    http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json(question)),
    http.get(`${BASE}/questions/:questionId/solution-sources`, () =>
      HttpResponse.json({ has_zjw_annotated_source: false, items: [] })),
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
  it('submits English questions in click order and saves the same preview from the library', async () => {
    const original = window.location.href
    const user = userEvent.setup()
    const ids = previewB.items.map(item => item.source_question_id)
    const selected = [...ids].reverse()
    const conditions = { ...previewB.conditions, grade: '高二', subject: 'english', question_ids: selected }
    const preview = {
      ...previewB, conditions, expires_at: new Date(Date.now() + 3_600_000).toISOString(),
      items: previewB.items.map((item, i) => ({
        ...item, source_question_id: selected[i],
        snapshot: { ...item.snapshot, subject: 'english', stem_text: 'Chosen ' + selected[i] },
      })),
    }
    const posts: unknown[] = []
    trackListRequests(() => pageOf(ids.map((id, i) => ({
      ...question, id, subject: 'english', grade: '高二', question_number: 100 + i,
    }))))
    server.use(
      http.post(BASE + '/paper-composer/previews', async ({ request }) => {
        posts.push(await request.json())
        return HttpResponse.json({ preview, counts: preview.counts, result_status: 'complete' })
      }),
      http.post(BASE + '/paper-composer/previews/' + preview.id + '/save', async ({ request }) => {
        posts.push(await request.json())
        return HttpResponse.json({
          ...preview, title: '高二练习', state: 'saved', saved_at: new Date().toISOString(), expires_at: null,
        })
      }),
    )
    try {
      window.history.replaceState(null, '', '/questions?subject=english&grade=高二')
      render(<QuestionLibrary />)
      await waitForListReady('题目列表')
      await user.click(screen.getByRole('button', { name: '多选' }))
      const compose = screen.getByRole('button', { name: '用所选题组卷' })
      expect(compose).toBeDisabled()
      for (const n of [101, 100]) await user.click(screen.getByRole('checkbox', { name: '选择题目 ' + n }))
      await user.click(compose)
      const panel = within(await screen.findByRole('region', { name: '英语手选组卷面板' }))
      expect(await panel.findByText('Chosen ' + selected[0])).toBeVisible()
      expect(posts).toEqual([{ request_key: expect.any(String), conditions }])
      await user.type(panel.getByPlaceholderText('请输入保存后的试卷标题'), '高二练习')
      await user.click(panel.getByRole('button', { name: '保存试卷' }))
      expect(await panel.findByRole('link', { name: '打开保存卷详情' })).toHaveAttribute('href', '/paper-composer/' + preview.id)
      expect(posts[1]).toEqual({ title: '高二练习', preview_hash: preview.preview_hash })
    } finally {
      window.history.replaceState(null, '', original)
    }
  })

  it('keeps English reading A/B/C filters in the URL and clears them outside reading', async () => {
    const original = window.location.href
    const user = userEvent.setup()
    const requests = trackListRequests(() => pageOf([]))
    try {
      window.history.replaceState(null, '', '/questions?subject=english&english_question_kind=reading_comprehension&english_reading_passage=B')
      render(<QuestionLibrary />)
      await waitForListReady('题目列表')
      expect(requests.at(-1)?.get('english_reading_passage')).toBe('B')
      expect(screen.getByRole('button', { name: 'B篇' })).toHaveAttribute('aria-pressed', 'true')
      for (const letter of ['C', 'A']) {
        const button = screen.getByRole('button', { name: letter + '篇' })
        await waitFor(() => expect(button).toBeEnabled())
        await user.click(button)
        await waitFor(() => expect(requests.at(-1)?.get('english_reading_passage')).toBe(letter))
        expect(requests.at(-1)?.get('english_question_kind')).toBe('reading_comprehension')
        await waitFor(() => expect(new URL(window.location.href).searchParams.get('english_reading_passage')).toBe(letter))
      }
      await waitFor(() => expect(screen.getByRole('button', { name: '完形填空' })).toBeEnabled())
      await user.click(screen.getByRole('button', { name: '完形填空' }))
      await waitFor(() => expect(requests.at(-1)?.get('english_question_kind')).toBe('cloze'))
      expect(requests.at(-1)?.has('english_reading_passage')).toBe(false)
      expect(screen.queryByRole('button', { name: 'B篇' })).toBeNull()
    } finally {
      window.history.replaceState(null, '', original)
    }
  })

  it('restores a written English kind, switches kind and clears it on subject change', async () => {
    const original = window.location.href
    const user = userEvent.setup()
    const requests = trackListRequests(() => pageOf([]))
    try {
      window.history.replaceState(null, '', '/questions?subject=english&english_question_kind=grammar_fill')
      render(<QuestionLibrary />)
      await waitForListReady('题目列表')
      expect(requests.at(-1)?.get('english_question_kind')).toBe('grammar_fill')
      expect(screen.getByRole('button', { name: '语法填空' })).toHaveAttribute('aria-pressed', 'true')
      expect(screen.queryByRole('button', { name: /听力|口语/ })).not.toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: '六选四（选句填空）' }))
      await waitFor(() => expect(requests.at(-1)?.get('english_question_kind')).toBe('sentence_restoration'))
      await waitFor(() => expect(screen.getByRole('button', { name: '数学' })).toBeEnabled())
      await user.click(screen.getByRole('button', { name: '数学' }))
      await waitFor(() => expect(requests.at(-1)?.get('subject')).toBe('math'))
      expect(requests.at(-1)?.has('english_question_kind')).toBe(false)
      expect(screen.queryByRole('button', { name: '语法填空' })).not.toBeInTheDocument()
    } finally {
      window.history.replaceState(null, '', original)
    }
  })

  it('restores English and grade together when returning to the library', async () => {
    const original = window.location.href
    const requests = trackListRequests(() => pageOf([]))
    try {
      window.history.replaceState(null, '', '/questions?subject=english&grade=高二&question_type=proof&search_mode=semantic&knowledge_state=missing')
      render(<QuestionLibrary />)
      await waitForListReady('题目列表')
      expect(requests.at(-1)?.get('subject')).toBe('english')
      expect(requests.at(-1)?.get('grade')).toBe('高二')
      expect(requests.at(-1)?.has('knowledge_state')).toBe(false)
      expect(requests.at(-1)?.has('question_type')).toBe(false)
      expect(screen.queryByRole('button', { name: '证明题' })).toBeNull()
      expect(screen.getByText('综合题（含整组语篇）')).toBeVisible()
      expect(requests.at(-1)?.get('search_mode')).not.toBe('semantic')
      expect(screen.queryByText('高中数学必修')).not.toBeInTheDocument()
    } finally {
      window.history.replaceState(null, '', original)
    }
  })

  it('submits Shanghai Physics questions in click order and restores Physics filters cleanly', async () => {
    const original = window.location.href
    const user = userEvent.setup()
    const ids = previewB.items.map(item => item.source_question_id)
    const selected = [...ids].reverse()
    const conditions = { ...previewB.conditions, grade: '高一', subject: 'physics', question_ids: selected }
    const preview = {
      ...previewB,
      conditions,
      expires_at: new Date(Date.now() + 3_600_000).toISOString(),
      items: previewB.items.map((item, i) => ({
        ...item,
        source_question_id: selected[i],
        snapshot: { ...item.snapshot, subject: 'physics', stem_text: '物理实验题 ' + selected[i] },
      })),
    }
    const posts: unknown[] = []
    const requests = trackListRequests(() => pageOf(ids.map((id, i) => ({
      ...question,
      id,
      subject: 'physics',
      grade: '高一',
      question_number: 200 + i,
    }))))
    server.use(
      http.post(BASE + '/paper-composer/previews', async ({ request }) => {
        posts.push(await request.json())
        return HttpResponse.json({ preview, counts: preview.counts, result_status: 'complete' })
      }),
      http.post(BASE + '/paper-composer/previews/' + preview.id + '/save', async ({ request }) => {
        posts.push(await request.json())
        return HttpResponse.json({
          ...preview,
          title: '高一物理阶段练习',
          state: 'saved',
          saved_at: new Date().toISOString(),
          expires_at: null,
        })
      }),
    )
    try {
      window.history.replaceState(null, '', '/questions?subject=physics&grade=高一&question_type=proof&search_mode=semantic')
      render(<QuestionLibrary />)
      await waitForListReady('题目列表')
      expect(requests.at(-1)?.get('subject')).toBe('physics')
      expect(requests.at(-1)?.get('grade')).toBe('高一')
      expect(requests.at(-1)?.has('question_type')).toBe(false)
      expect(screen.queryByRole('button', { name: '证明题' })).toBeNull()
      expect(screen.getByText('实验与计算综合题')).toBeVisible()
      await user.click(screen.getByRole('button', { name: '多选' }))
      const compose = screen.getByRole('button', { name: '用所选题组卷' })
      expect(compose).toBeDisabled()
      for (const n of [201, 200]) await user.click(screen.getByRole('checkbox', { name: '选择题目 ' + n }))
      await user.click(compose)
      const panel = within(await screen.findByRole('region', { name: '物理手选组卷面板' }))
      expect(await panel.findByText('物理实验题 ' + selected[0])).toBeVisible()
      expect(posts).toEqual([{ request_key: expect.any(String), conditions }])
      await user.type(panel.getByPlaceholderText('请输入保存后的试卷标题'), '高一物理阶段练习')
      await user.click(panel.getByRole('button', { name: '保存试卷' }))
      expect(await panel.findByRole('link', { name: '打开保存卷详情' })).toHaveAttribute('href', '/paper-composer/' + preview.id)
      expect(posts[1]).toEqual({ title: '高一物理阶段练习', preview_hash: preview.preview_hash })
    } finally {
      window.history.replaceState(null, '', original)
    }
  })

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
    expect(source.closest('p')?.className).toMatch(/break-words|overflow-wrap|anywhere/)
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

  it('exposes both sort buttons and highlights the active one', async () => {
    trackListRequests(() => pageOf([question]))
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    expect(sortFieldButton('最新')).toHaveClass('text-blue-600')
    expect(sortFieldButton('题干排序')).not.toHaveClass('text-blue-600')
  })

  it('switches field with the documented default direction and toggles on repeat clicks', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    await clickSortField(user, '题干排序')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('asc')
    expect(requests[requests.length - 1].get('page')).toBe('1')
    expect(sortFieldButton('题干排序')).toHaveClass('text-blue-600')

    await clickSortField(user, '题干排序')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_order')).toBe('desc'))

    await clickSortField(user, '最新')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('created_at'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('desc')
    expect(requests[requests.length - 1].get('page')).toBe('1')
    expect(sortFieldButton('最新')).toHaveClass('text-blue-600')
  })

  it('activates sorting from the keyboard with Enter and Space', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    sortFieldButton('题干排序').focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('asc')

    sortFieldButton('最新').focus()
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

    await user.click(screen.getByRole('button', { name: '填空题' }))
    await user.selectOptions(screen.getByLabelText('状态'), 'provisional')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[requests.length - 1].get('quality_status')).toBe('provisional'))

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
    await clickSortField(user, '题干排序')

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

    await clickSortField(user, '题干排序')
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
    expect(sortFieldButton('最新')).toBeDisabled()
    expect(sortFieldButton('题干排序')).toBeDisabled()
    expect(screen.getByLabelText('题干、知识与方法')).toBeDisabled()
    await user.click(sortFieldButton('题干排序'))
    await user.click(screen.getByRole('button', { name: /搜索/ }))
    expect(requests).toHaveLength(1)

    gate.resolve()
    expect(await screen.findByText('已知集合 A…')).toBeVisible()
    expect(requests).toHaveLength(1)
  })
})

describe('question library and detail', () => {
  it('英语阅读将原文内编号和表格留在原文，各小题只显示自己的题干与选项', async () => {
    const passage = 'Camp rules\n\n1. Bring a pen.\n\n2. Read the timetable.\n\n| Time | Place |\n| --- | --- |\n| 9 am | Pier |'
    const items = [
      { number: '60', stem: 'What should you bring?', words: ['A hat', 'A pen', 'A map', 'A book'] },
      { number: '61', stem: 'When do we meet?', words: ['Eight', 'Nine', 'Ten', 'Eleven'] },
    ].map(({ words, ...item }) => ({ ...item, options: words.map((text, n) => ({ label: 'ABCD'[n], text })) }))
    const stem = [passage, ...items.map(item =>
      [`${item.number}. ${item.stem}`, ...item.options.map(o => `${o.label}. ${o.text}`)].join('\n'))].join('\n\n')
    server.use(http.get(`${BASE}/questions/q-1`, () => HttpResponse.json({
      ...question, subject: 'english', question_type: 'subjective', english_question_kind: 'reading_comprehension',
      english_reading_passage: 'B', english_group: { passage, items }, stem_text: stem,
      options_json: null, answer_text: null, solution_text: null,
    })))
    render(<QuestionDetail questionId="q-1" />)
    const article = (await screen.findByText('阅读原文')).closest('section')!
    expect(within(article).getByText('B篇')).toBeVisible()
    expect(article).toHaveTextContent(/Camp rules.*1\. Bring a pen.*2\. Read the timetable/)
    expect(within(article).getByRole('table')).toHaveTextContent('Pier')
    expect(article).not.toHaveTextContent('What should you bring?')
    expect(document.body).toHaveTextContent(/60.*What should you bring\?.*A hat.*A book.*61.*When do we meet\?.*Eight.*Eleven/)
    expect(document.body.textContent?.match(/What should you bring/g)).toHaveLength(1)
  })

  it('无解答时只读展示暂未收录，不再提供人工补充入口，整题仍可编辑', async () => {
    const user = userEvent.setup()
    server.use(http.get(`${BASE}/questions/q-1`, () => HttpResponse.json({
      ...question, options_json: null, answer_text: null, solution_text: null,
    })))
    render(<QuestionDetail questionId="q-1" />)
    await screen.findByRole('heading', { name: '题目详情' })
    expect(screen.queryByRole('button', { name: '补充答案与解析' })).toBeNull()
    expect(screen.queryByRole('button', { name: '更多复制方式' })).toBeNull()
    expect(screen.queryByText('暂未收录原始答案与解析')).toBeNull()

    await user.click(screen.getByRole('button', { name: '原卷解析' }))
    expect(await screen.findByText('暂未收录原始答案与解析')).toBeVisible()
    expect(screen.queryByRole('button', { name: '补充答案与解析' })).toBeNull()

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    const editor = screen.getByRole('region', { name: '编辑题目' })
    expect(within(editor).getByRole('textbox', { name: '答案' })).toBeVisible()
    expect(within(editor).getByRole('textbox', { name: '解析' })).toBeVisible()
  })

  it('仅有原图时默认收起，展开后才读取来源，失败可重试且不误报空状态', async () => {
    const user = userEvent.setup()
    const requests: string[] = []
    const observe = ({ request }: { request: Request }) => requests.push(new URL(request.url).pathname)
    server.events.on('request:start', observe)
    try {
      server.use(
        http.get(`${BASE}/questions/q-1`, () => HttpResponse.json({ ...question, answer_text: null, solution_text: null })),
        http.get(`${BASE}/questions/q-1/solution-sources`, () => new HttpResponse(null, { status: 503 }), { once: true }),
        http.get(`${BASE}/questions/q-1/solution-sources`, () => HttpResponse.json({
          has_zjw_annotated_source: true,
          items: [{ id: 's1', paper_id: 'paper-1', paper_title: '甲卷', source_order: 1, question_no: '11' }],
        })),
      )
      render(<QuestionDetail questionId="q-1" />)
      await screen.findByRole('heading', { name: '题目详情' })
      expect(requests.some((path) => path.endsWith('/solution-sources'))).toBe(false)
      expect(screen.queryByRole('img', { name: /原解析/ })).toBeNull()
      expect(screen.queryByText('暂未收录原始答案与解析')).toBeNull()

      await user.click(screen.getByRole('button', { name: '原卷解析' }))
      const alert = await waitFor(() => {
        const found = screen.getAllByRole('alert').find((node) => node.textContent?.includes('解析来源加载失败'))
        if (!found) throw new Error('尚未出现解析来源加载失败提示')
        return found
      })
      expect(alert).toHaveTextContent('解析来源加载失败')
      expect(screen.queryByText('暂未收录原始答案与解析')).toBeNull()
      await user.click(within(alert).getByRole('button', { name: '重试' }))
      expect(await screen.findByRole('img', { name: /原解析/ })).toHaveAttribute('src', '/api/v1/questions/q-1/solution-sources/s1/image')
      expect(screen.queryByText('暂未收录原始答案与解析')).toBeNull()
    } finally {
      server.events.removeListener('request:start', observe)
    }
  })

  it('按页面选项标签复制纯文本，按需检索并收起相似题', async () => {
    const user = userEvent.setup()
    const clipboard = vi.spyOn(navigator.clipboard, 'writeText')
    const queries: string[] = []
    server.use(http.get(`${BASE}/questions/q-1/similar`, ({ request }) => {
      queries.push(new URL(request.url).search)
      return HttpResponse.json({ items: [{ ...question, id: 'q-2', stem_text: '相似问题', similarity: 0.91, structural_match: true }] })
    }))
    render(<QuestionDetail questionId="q-1" />)
    const copy = await screen.findByRole('button', { name: '更多复制方式' })
    await user.click(copy)
    await user.keyboard('{Escape}')
    expect(copy).toHaveFocus()
    expect(copy).toHaveAttribute('aria-expanded', 'false')
    await user.click(copy)
    await user.click(screen.getByRole('button', { name: '复制题干和选项' }))
    expect(clipboard).toHaveBeenCalledWith('已知集合 A…\n\nA. 1\nB. 2')
    expect(queries).toEqual([])
    await user.click(screen.getByRole('button', { name: '查找相似题' }))
    expect(await screen.findByRole('link', { name: '相似问题' })).toHaveAttribute('href', '/questions/q-2')
    expect(queries).toEqual(['?limit=10'])
    await user.click(screen.getByRole('button', { name: '收起相似题' }))
    expect(screen.queryByText('相似问题')).toBeNull()
  })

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

    await user.click(await screen.findByRole('button', { name: '更多操作' }))
    await user.click(screen.getByRole('button', { name: '删除题目' }))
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

    await user.click(await screen.findByRole('button', { name: '题库解析' }))
    const other = await screen.findByRole('region', { name: '其他解答' })
    expect(within(other).getByText('人工编辑')).toBeVisible()
    expect(within(other).getByText('解析正文')).toBeVisible()
    expect(within(other).queryByText('AI 自动生成')).not.toBeInTheDocument()
    expect(screen.queryByText('原文识别')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'AI 解答' }))
    const aiSection = await screen.findByRole('region', { name: '历史 AI 解答' })
    expect(within(aiSection).getByText('AI 自动生成')).toBeVisible()
    expect(within(aiSection).getByText('答案')).toBeVisible()
    expect(screen.queryByRole('region', { name: '其他解答' })).not.toBeInTheDocument()
  })

  it('does not fabricate provenance when the backend has no record', async () => {
    server.use(
      http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json({
        ...question, answer_text: 'A', solution_text: '解析正文', content_provenance: null,
      })),
    )
    const user = userEvent.setup()
    render(<QuestionDetail questionId="q-1" />)

    await user.click(await screen.findByRole('button', { name: '题库解析' }))
    expect(await screen.findByText('解析正文')).toBeVisible()
    const other = await screen.findByRole('region', { name: '其他解答' })
    expect(within(other).getAllByText('来源未标注')).toHaveLength(2)
    for (const label of ['原文识别', 'AI 自动生成', '人工编辑', '未保存修改']) {
      expect(within(other).queryByText(label)).not.toBeInTheDocument()
    }
    expect(screen.queryByRole('region', { name: '原解析（原文识别）' })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '历史 AI 解答' })).not.toBeInTheDocument()
  })

  it('displays analysis and key point fields in solution views and full copy text', async () => {
    const user = userEvent.setup()
    const clipboardSpy = vi.spyOn(navigator.clipboard, 'writeText')
    server.use(
      http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json({
        ...question,
        answer_text: 'A',
        analysis_text: '先求定义域再分类讨论。',
        solution_text: '详解步骤如下。',
        key_point_text: '本题关键在于端点取舍。',
        content_provenance: {
          answer: { source: 'original', content_hash: 'a'.repeat(64) },
          analysis: { source: 'original', content_hash: 'b'.repeat(64) },
          solution: { source: 'original', content_hash: 'c'.repeat(64) },
          key_point: { source: 'original', content_hash: 'd'.repeat(64) },
        },
      })),
    )
    render(<QuestionDetail questionId="q-1" />)
    await user.click(await screen.findByRole('button', { name: '原卷解析' }))
    expect(await screen.findByRole('region', { name: '原解析（原文识别）' })).toBeVisible()
    expect(await screen.findByText('先求定义域再分类讨论。')).toBeVisible()
    expect(screen.getByText('详解步骤如下。')).toBeVisible()
    expect(screen.getByText('本题关键在于端点取舍。')).toBeVisible()
    expect(screen.getAllByText('原文识别')).toHaveLength(4)

    await user.click(screen.getByRole('button', { name: '更多复制方式' }))
    await user.click(screen.getByRole('button', { name: '复制题目与解答文本' }))
    expect(clipboardSpy).toHaveBeenCalledWith(expect.stringContaining('【分析】\n先求定义域再分类讨论。'))
    expect(clipboardSpy).toHaveBeenCalledWith(expect.stringContaining('【点睛】\n本题关键在于端点取舍。'))
  })
})

describe('annotated question solution views', () => {
  const original = '题库解析'
  const ai = 'AI 解答'
  const sources = [
    { id: 's1', paper_id: 'paper-1', paper_title: '甲卷', source_order: 1, question_no: '11' },
    { id: 's2', paper_id: 'paper-1', paper_title: '甲卷', source_order: 2, question_no: '12' },
    { id: 's3', paper_id: 'paper-2', paper_title: '乙卷', source_order: 1, question_no: '13' },
  ]
  function annotated(items = sources, overrides: Record<string, unknown> = {}) {
    server.use(
      http.get(`${BASE}/questions/:questionId/solution-sources`, () =>
        HttpResponse.json({ has_zjw_annotated_source: true, items })),
      http.get(`${BASE}/questions/:questionId`, ({ params }) =>
        HttpResponse.json({ ...question, id: params.questionId, ...overrides })),
    )
  }
  function openPaperSource(solutionSourceId = 's2', solutionView = 'original', sourceOrder = '2') {
    return QuestionPage({
      params: Promise.resolve({ questionId: 'q-1' }),
      searchParams: Promise.resolve({ fromPaper: 'paper-1', solutionSourceId, solutionView, sourceOrder }),
    })
  }
  const sourceUrl = (id: string) => `/api/v1/questions/q-1/solution-sources/${id}/image`
  const button = (name: string) => screen.getByRole('button', { name })

  it('opens exact paper occurrence and keeps a stale or mismatched source from showing a different image', async () => {
    annotated()
    const view = render(await openPaperSource())
    expect(await screen.findByRole('img', { name: /原解析/ })).toHaveAttribute('src', sourceUrl('s2'))
    expect(button(original)).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('region', { name: '其他解答' })).toHaveTextContent('解析正文')
    expect(screen.queryByRole('region', { name: '历史 AI 解答' })).toBeNull()
    for (const invalid of ['missing', 's3', 's1', '']) {
      view.rerender(await openPaperSource(invalid))
      expect(await screen.findByText(/未留存原图|原解析来源不可用/)).toBeVisible()
      expect(screen.queryByRole('img', { name: /原解析/ })).not.toBeInTheDocument()
    }
  })

  it('AI 入口切回原始解答时展示首张原解析图', async () => {
    annotated()
    const user = userEvent.setup()
    render(await QuestionPage({
      params: Promise.resolve({ questionId: 'q-1' }),
      searchParams: Promise.resolve({ solutionView: 'ai' }),
    }))
    expect(await screen.findByRole('button', { name: ai })).toHaveAttribute('aria-pressed', 'true')
    await user.click(screen.getByRole('button', { name: original }))
    expect(await screen.findByRole('img', { name: /原解析/ })).toHaveAttribute('src', sourceUrl('s1'))
    expect(screen.queryByText('未留存原图')).toBeNull()
  })

  it('switching views never requests generation and keeps the original separate from a human edit', async () => {
    annotated(sources, { content_provenance: { solution: { source: 'human', content_hash: 'a'.repeat(64) } } })
    const requests: string[] = []
    const observe = ({ request }: { request: Request }) => requests.push(`${request.method} ${new URL(request.url).pathname}`)
    server.events.on('request:start', observe)
    try {
      const user = userEvent.setup()
      render(<QuestionDetail questionId="q-1" />)
      const originalButton = await screen.findByRole('button', { name: original })
      const aiButton = screen.getByRole('button', { name: ai })
      expect(originalButton).toHaveAttribute('aria-pressed', 'false')
      expect(aiButton).toHaveAttribute('aria-pressed', 'true')
      expect(screen.queryByRole('img', { name: /原解析/ })).not.toBeInTheDocument()
      // 初始读取一次处理状态用于互斥与状态展示；切换解析视图不重复读取。
      await waitFor(() => expect(requests.filter((entry) => entry.includes('/processing'))).toHaveLength(1))
      await user.click(originalButton)
      expect(await screen.findByRole('img', { name: /原解析/ })).toHaveAttribute('src', sourceUrl('s1'))
      const select = screen.getByRole('combobox', { name: /原解析来源/ })
      expect(within(select).getByRole('option', { name: /乙卷.*13/ })).toHaveValue('s3')
      await user.selectOptions(select, 's3')
      for (let i = 0; i < 2; i++) {
        expect(screen.getByRole('img', { name: /原解析/ })).toHaveAttribute('src', sourceUrl('s3'))
        await user.click(button(ai))
        expect(button(ai)).toHaveAttribute('aria-pressed', 'true')
        expect(await screen.findByRole('region', { name: 'AI 解答内容' })).toBeVisible()
        expect(screen.queryByRole('img', { name: /原解析/ })).not.toBeInTheDocument()
        expect(screen.queryByRole('region', { name: '其他解答' })).not.toBeInTheDocument()
        expect(screen.queryByRole('region', { name: '历史 AI 解答' })).not.toBeInTheDocument()
        await user.click(button(original))
        const other = screen.getByRole('region', { name: '其他解答' })
        expect(within(other).getByText('人工编辑')).toBeVisible()
        expect(within(other).getByText('解析正文')).toBeVisible()
      }
      expect(requests.length).toBeGreaterThan(0)
      expect(requests.every((entry) => entry.startsWith('GET ') && !entry.includes('generate'))).toBe(true)
      expect(requests.filter((entry) => entry.includes('/processing'))).toHaveLength(1)
      expect(requests.filter((entry) => entry.includes('/solution-sources'))).toHaveLength(1)
    } finally {
      server.events.removeListener('request:start', observe)
    }
  })

  it.each([false, true])('does not label original text or unbound figures as AI (figure only %s)', async (figureOnly) => {
    annotated(sources, {
      answer_text: null, solution_text: figureOnly ? null : '解析正文',
      figures: [{ artifact_id: 'f1', path: 'diagram.png', role: 'solution' }],
      content_provenance: { solution: { source: 'original', content_hash: 'b'.repeat(64) } },
    })
    render(await openPaperSource('s2', 'ai'))
    expect(await screen.findByRole('button', { name: ai })).toHaveAttribute('aria-pressed', 'true')
    expect(await screen.findByRole('region', { name: 'AI 解答内容' })).toBeVisible()
    expect(screen.queryByRole('img', { name: /解析配图/ })).toBeNull()
    expect(screen.queryByText('解析正文')).toBeNull()
    expect(screen.queryByRole('region', { name: '历史 AI 解答' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: /原卷解析|题库解析/ }))
    expect(screen.getByRole('img', { name: /解析配图/ })).toHaveAttribute('src', '/api/v1/questions/q-1/figures/f1')
    if (!figureOnly) {
      const originalSection = screen.getByRole('region', { name: '原解析（原文识别）' })
      expect(originalSection).toHaveTextContent('解析正文')
      expect(within(originalSection).queryByText('AI 自动生成')).toBeNull()
    }
    expect(screen.queryByRole('region', { name: '历史 AI 解答' })).toBeNull()
  })

  it('keeps missing historical originals and empty AI content explicit', async () => {
    annotated([], { answer_text: null, solution_text: null })
    server.use(http.get(`${BASE}/questions/q-1/processing`, () => HttpResponse.json({
      question_id: 'q-1', version: 3, input_hash: 'a'.repeat(64), status: 'pending',
      index_status: 'unavailable', index_error: null, settings_url: '/settings/models', run: null,
    })))
    const user = userEvent.setup()
    render(await openPaperSource())
    expect(await screen.findByText(/未留存原图/)).toBeVisible()
    await user.click(button(ai))
    expect(await screen.findByText(/暂无 AI 解答/)).toBeVisible()
    expect(screen.queryByText('暂无 AI 生成解析')).toBeNull()
    expect(screen.queryByRole('region', { name: '历史 AI 解答' })).toBeNull()
  })

  it('zooms a keyboard-accessible original and resets its zoom when switching papers', async () => {
    annotated(sources, { answer_text: null, solution_text: null, figures: [] })
    const user = userEvent.setup()
    render(await openPaperSource())
    const zoom = await screen.findByRole('button', { name: '放大原图' })
    zoom.focus()
    await user.keyboard('{Enter}')
    expect(button('适应宽度')).toHaveAttribute('aria-pressed', 'true')
    await user.tab()
    expect(screen.getByRole('region', { name: /原解析图片/ })).toHaveFocus()
    await user.selectOptions(screen.getByRole('combobox', { name: /原解析来源/ }), 's3')
    expect(button('放大原图')).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('img', { name: /原解析/ })).toHaveAttribute('src', sourceUrl('s3'))
    await user.click(button(ai))
    expect(await screen.findByRole('region', { name: 'AI 解答内容' })).toBeVisible()
    expect(screen.queryByRole('img', { name: /原解析/ })).not.toBeInTheDocument()
    expect(screen.queryByText('暂无 AI 生成解析')).toBeNull()
    expect(screen.queryByRole('region', { name: '历史 AI 解答' })).toBeNull()
  })

  it('同题分开显示已核对来源的原解、AI 解析和来源未知字段', async () => {
    server.use(http.get(`${BASE}/questions/q-1`, () => HttpResponse.json({
      ...question, analysis_text: '解题思路', content_provenance: {
        answer: { source: 'original', content_hash: 'a'.repeat(64) },
        analysis: { source: 'ai_generated', content_hash: 'b'.repeat(64) },
        solution: { source: 'ai_generated', content_hash: '' },
      },
    })))
    render(<QuestionDetail questionId="q-1" />)
    await userEvent.click(await screen.findByRole('button', { name: '题库解析' }))
    expect(screen.getByRole('region', { name: '原解析（原文识别）' })).toHaveTextContent('原文识别')
    expect(screen.getByRole('region', { name: '其他解答' })).toHaveTextContent('来源未标注解析正文')
    expect(screen.queryByRole('region', { name: '历史 AI 解答' })).not.toBeInTheDocument()
    expect(screen.queryByText('解题思路')).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'AI 解答' }))
    const aiSection = await screen.findByRole('region', { name: '历史 AI 解答' })
    expect(within(aiSection).getByText('解题思路')).toBeVisible()
    expect(within(aiSection).getByText('AI 自动生成')).toBeVisible()
    expect(within(aiSection).queryByText('解析正文')).toBeNull()
    expect(screen.queryByRole('region', { name: '原解析（原文识别）' })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '其他解答' })).not.toBeInTheDocument()
  })

  it('打印只准备学生题面和选项图，排除已展开的解答、备注、未分类图和来源', async () => {
    server.use(http.get(`${BASE}/questions/q-1`, () => HttpResponse.json({
      ...question, notes_text: '教师备注', figures: [
        { artifact_id: 'stem', path: 'stem.png', role: 'stem' },
        { artifact_id: 'option', path: 'option.png', role: 'stem', option_label: 'B' },
        { artifact_id: 'solution', path: 'solution.png', role: 'solution' },
        { artifact_id: 'unclassified', path: 'unsure.png', role: null },
      ],
    })))
    const print = vi.spyOn(window, 'print').mockImplementation(() => {})
    try {
      const { container } = render(<QuestionDetail questionId="q-1" />)
      await userEvent.click(await screen.findByRole('button', { name: '题库解析' }))
      expect(await screen.findByText('解析正文')).toBeVisible()
      const area = container.querySelector<HTMLElement>('[data-student-question-content]')
      expect(area).toHaveTextContent('已知集合 A…')
      expect(area).not.toHaveTextContent(/教师备注|解析正文|试卷|未分类/)
      const images = Array.from(area?.querySelectorAll('img') ?? [])
      expect(images.map((image) => image.getAttribute('src'))).toEqual([
        '/api/v1/questions/q-1/figures/option', '/api/v1/questions/q-1/figures/stem',
      ])
      const ready = Promise.withResolvers<void>()
      for (const img of images) {
        Object.defineProperty(img, 'naturalWidth', { value: 32 })
        img.decode = () => ready.promise
      }
      await userEvent.click(screen.getByRole('button', { name: '打印题面' }))
      expect(print).not.toHaveBeenCalled()
      ready.resolve()
      await waitFor(() => expect(print).toHaveBeenCalledOnce())
      fireEvent.error(images[0])
      await userEvent.click(screen.getByRole('button', { name: '打印题面' }))
      expect(await screen.findByText(/题图或字体未能准备完毕/)).toBeVisible()
      expect(print).toHaveBeenCalledOnce()
    } finally {
      print.mockRestore()
    }
  })

  it('shows only the existing answer for a question without an annotated source', async () => {
    const user = userEvent.setup()
    render(<QuestionDetail questionId="q-1" />)
    await user.click(await screen.findByRole('button', { name: '题库解析' }))
    expect(await screen.findByText('解析正文')).toBeVisible()
    expect(screen.getByRole('region', { name: '其他解答' })).toHaveTextContent('解析正文')
    expect(screen.queryByRole('region', { name: '原解析（原文识别）' })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '历史 AI 解答' })).not.toBeInTheDocument()
    expect(screen.queryByText('未留存原图')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'AI 解答' })).toBeVisible()
  })

  it('clears stale image on navigation and allows retry after an image request fails', async () => {
    annotated()
    const user = userEvent.setup()
    const view = render(await openPaperSource())
    const image = await screen.findByRole('img', { name: /原解析/ })
    fireEvent.error(image)
    expect(view.auth.checkResourceSession).toHaveBeenCalled()
    await user.click(await screen.findByRole('button', { name: /重试/ }))
    expect(screen.getByRole('img', { name: /原解析/ })).toHaveAttribute('src', sourceUrl('s2'))
    view.rerender(<QuestionDetail questionId="q-2" />)
    expect(screen.queryByRole('img', { name: /原解析/ })).not.toBeInTheDocument()
    expect(await screen.findByRole('button', { name: '题库解析' })).toHaveAttribute('aria-pressed', 'false')
  })
})

describe('question library fine filters', () => {
  const TEXT_OPTIONS = [
    { value: '', label: '不限' },
    { value: 'present', label: '有正文' },
    { value: 'missing', label: '无正文' },
  ]
  const STATE_OPTIONS = [
    { value: '', label: '不限' },
    { value: 'confirmed_current', label: '已确认（当前有效）' },
    { value: 'ai_current', label: 'AI 生成' },
    { value: 'stale', label: '已过期' },
    { value: 'unrecorded', label: '未记录' },
  ]

  /** 读取 select 的 value 与可见文案，锁定后端枚举契约。 */
  function optionPairs(select: HTMLElement) {
    return within(select).getAllByRole('option').map((option) => [
      (option as HTMLOptionElement).value,
      option.textContent,
    ])
  }

  function expectedPairs(options: { value: string; label: string }[]) {
    return options.map((option) => [option.value, option.label])
  }

  it('exposes accessible source title and body/metadata fine-filter controls', async () => {
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    expect(screen.getByLabelText('来源标题')).toHaveAttribute('maxlength', '120')
    expect(optionPairs(screen.getByLabelText('答案正文'))).toEqual(expectedPairs(TEXT_OPTIONS))
    expect(optionPairs(screen.getByLabelText('解析正文'))).toEqual(expectedPairs(TEXT_OPTIONS))
    expect(optionPairs(screen.getByLabelText('知识点状态'))).toEqual(expectedPairs(STATE_OPTIONS))
    expect(optionPairs(screen.getByLabelText('难度状态'))).toEqual(expectedPairs(STATE_OPTIONS))
  })

  it('trims source_title, keeps wildcard characters literal and caps input at 120 characters', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    const input = screen.getByLabelText('来源标题')
    await user.type(input, '  2026 徐汇  ')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[requests.length - 1].get('source_title')).toBe('2026 徐汇'))
    await waitForListReady('题目列表')

    await user.clear(input)
    await user.type(input, '100%_讲')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[requests.length - 1].get('source_title')).toBe('100%_讲'))
    await waitForListReady('题目列表')

    await user.clear(input)
    await user.type(input, 'x'.repeat(130))
    expect(input).toHaveValue('x'.repeat(120))
  })

  it('sorts with the applied fine filters and keeps edited drafts in the form', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    const sourceTitle = screen.getByLabelText('来源标题')
    await user.type(sourceTitle, '已应用')
    await user.selectOptions(screen.getByLabelText('答案正文'), 'present')
    expect(requests).toHaveLength(1)

    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[1]?.get('source_title')).toBe('已应用'))
    await waitForListReady('题目列表')

    await user.clear(sourceTitle)
    await user.type(sourceTitle, '未提交')
    await user.selectOptions(screen.getByLabelText('答案正文'), 'missing')
    await user.selectOptions(screen.getByLabelText('知识点状态'), 'stale')
    expect(requests).toHaveLength(2)
    await clickSortField(user, '题干排序')

    await waitFor(() => expect(requests[2]?.get('sort_by')).toBe('name'))
    const params = requests[2]
    expect(params.get('source_title')).toBe('已应用')
    expect(params.get('answer_text_status')).toBe('present')
    expect(params.get('knowledge_state')).toBeNull()
    expect(sourceTitle).toHaveValue('未提交')
    expect(screen.getByLabelText('答案正文')).toHaveValue('missing')
  })

  it('applies fine filters under their exact query parameter names', async () => {
    const requests = trackListRequests(() => pageOf([question]))
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    await user.type(screen.getByLabelText('来源标题'), ' 徐汇 ')
    await user.selectOptions(screen.getByLabelText('答案正文'), 'present')
    await user.selectOptions(screen.getByLabelText('解析正文'), 'missing')
    await user.selectOptions(screen.getByLabelText('知识点状态'), 'ai_current')
    await user.selectOptions(screen.getByLabelText('难度状态'), 'stale')
    await user.click(screen.getByRole('button', { name: '搜索' }))

    await waitFor(() => expect(requests[requests.length - 1].get('knowledge_state')).toBe('ai_current'))
    const params = requests[requests.length - 1]
    expect(params.get('source_title')).toBe('徐汇')
    expect(params.get('answer_text_status')).toBe('present')
    expect(params.get('solution_text_status')).toBe('missing')
    expect(params.get('knowledge_state')).toBe('ai_current')
    expect(params.get('difficulty_state')).toBe('stale')
    expect(params.get('page')).toBe('1')
    // 参数名必须是后端契约的 snake_case，不能把前端字段名直接透传。
    for (const key of params.keys()) expect(key).not.toMatch(/[A-Z]/)
  })

  it('keeps applied fine filters, not drafts, when paging', async () => {
    const requests = trackListRequests((params) => {
      const page = Number(params.get('page') || '1')
      return pageOf([
        { ...question, id: `q-${page}`, stem_text: page === 1 ? '第一页题目' : '第二页题目' },
      ], 21, page)
    })
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    await user.type(screen.getByLabelText('来源标题'), '徐汇')
    await user.selectOptions(screen.getByLabelText('答案正文'), 'present')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[requests.length - 1].get('source_title')).toBe('徐汇'))
    await waitForListReady('题目列表')

    await user.clear(screen.getByLabelText('来源标题'))
    await user.type(screen.getByLabelText('来源标题'), '未提交')
    await user.selectOptions(screen.getByLabelText('知识点状态'), 'stale')
    await user.click(screen.getByRole('button', { name: '下一页' }))

    await screen.findByText('第二页题目')
    const params = requests[requests.length - 1]
    expect(params.get('page')).toBe('2')
    expect(params.get('source_title')).toBe('徐汇')
    expect(params.get('answer_text_status')).toBe('present')
    expect(params.get('knowledge_state')).toBeNull()
  })

  it('resets filters to the first page with the applied sort and omits new parameters', async () => {
    const requests = trackListRequests((params) => {
      const page = Number(params.get('page') || '1')
      return pageOf([
        { ...question, id: `q-${page}`, stem_text: page === 1 ? '第一页题目' : '第二页题目' },
      ], 21, page)
    })
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    await user.type(screen.getByLabelText('题干、知识与方法'), '函数')
    await user.click(screen.getByRole('button', { name: '选择题' }))
    await user.type(screen.getByLabelText('来源标题'), '徐汇')
    await user.selectOptions(screen.getByLabelText('答案正文'), 'present')
    await user.selectOptions(screen.getByLabelText('解析正文'), 'missing')
    await user.selectOptions(screen.getByLabelText('知识点状态'), 'ai_current')
    await user.selectOptions(screen.getByLabelText('难度状态'), 'stale')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[requests.length - 1].get('difficulty_state')).toBe('stale'))
    await waitForListReady('题目列表')

    await clickSortField(user, '题干排序')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    await waitForListReady('题目列表')
    await user.click(screen.getByRole('button', { name: '下一页' }))
    await screen.findByText('第二页题目')

    await user.click(screen.getByRole('button', { name: '重置筛选' }))

    await waitFor(() => expect(requests[requests.length - 1].get('page')).toBe('1'))
    const params = requests[requests.length - 1]
    expect(params.get('sort_by')).toBe('name')
    expect(params.get('sort_order')).toBe('asc')
    for (const key of [
      'q', 'question_type', 'quality_status', 'processing_status', 'source_title',
      'answer_text_status', 'solution_text_status', 'knowledge_state', 'difficulty_state',
    ]) {
      expect(params.get(key)).toBeNull()
    }
    expect(screen.getByLabelText('来源标题')).toHaveValue('')
    expect(screen.getByLabelText('答案正文')).toHaveValue('')
    expect(screen.getByLabelText('知识点状态')).toHaveValue('')
  })

  it('returns to the first page on reset even when no filters were applied', async () => {
    const requests = trackListRequests((params) => {
      const page = Number(params.get('page') || '1')
      return pageOf([
        { ...question, id: `q-${page}`, stem_text: page === 1 ? '第一页题目' : '第二页题目' },
      ], 21, page)
    })
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady('题目列表')

    await user.click(screen.getByRole('button', { name: '下一页' }))
    await screen.findByText('第二页题目')

    await user.click(screen.getByRole('button', { name: '重置筛选' }))

    await waitFor(() => expect(requests[requests.length - 1].get('page')).toBe('1'))
    const params = requests[requests.length - 1]
    expect(params.get('sort_by')).toBe('created_at')
    expect(params.get('sort_order')).toBe('desc')
    expect(params.get('source_title')).toBeNull()
    expect(params.get('answer_text_status')).toBeNull()
    expect(params.get('knowledge_state')).toBeNull()
  })
})
