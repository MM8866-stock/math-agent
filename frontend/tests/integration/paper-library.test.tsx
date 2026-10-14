// 模块职责：前端自动化测试（frontend/tests/integration/paper-library.test.tsx）。

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse, type JsonBodyType } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { PaperDetail } from '@/features/papers/PaperDetail'
import { PaperLibrary } from '@/features/papers/PaperLibrary'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const paper = {
  id: 'paper-1',
  paper_title: '2026年徐汇期末',
  source_provider: 'zjw',
  source_title: '组卷网页面标题',
  original_filename: 'source-file.pdf',
  subject: 'math',
  stage: 'high_school',
  grade: 'grade_10',
  semester: null,
  exam_year: 2026,
  region: '徐汇',
  exam_type: '期末',
  source_citation: '2026年徐汇期末',
  question_count: 20,
  current_result_job_id: 'job-current',
  version: 3,
  created_at: '2026-07-12T00:00:00Z',
  updated_at: '2026-07-12T00:00:00Z',
}

/** 记录试卷列表请求的查询参数，供排序与筛选契约断言使用。 */
function trackListRequests(respond: (params: URLSearchParams) => HttpResponse<JsonBodyType> | JsonBodyType) {
  const requests: URLSearchParams[] = []
  server.use(
    http.get(`${BASE}/papers`, ({ request }) => {
      const params = new URL(request.url).searchParams
      requests.push(params)
      const body = respond(params)
      return body instanceof HttpResponse ? body : HttpResponse.json(body)
    }),
  )
  return requests
}

/** 试卷列表请求的统一返回体。 */
function pageOf(items: unknown[], total = items.length, page = 1): Record<string, unknown> {
  return { items, total, page, page_size: 20 }
}

/** 找到排序下拉框；两库的排序控件都以「排序」为可访问名。 */
function sortSelect() {
  return screen.getByRole('combobox', { name: /排序/ })
}

/** 按选项值选择排序，避免依赖选项文案。 */
async function selectSort(user: ReturnType<typeof userEvent.setup>, value: string) {
  await user.selectOptions(sortSelect(), value)
}

/** 找到试卷库的来源筛选下拉框。 */
function sourceSelect() {
  return screen.getByRole('combobox', { name: /来源/ })
}

/** 入库日期范围的两个原生日期输入，按 [开始, 结束] 顺序返回。 */
function dateInputs(container: HTMLElement) {
  return Array.from(container.querySelectorAll<HTMLInputElement>('input[type="date"]'))
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/papers`, () => HttpResponse.json(pageOf([paper]))),
    http.get(`${BASE}/papers/:paperId`, () =>
      HttpResponse.json({
        ...paper,
        source_info: {
          source_external_id: '123',
          source_title: '组卷网页面标题',
          original_filename: 'source-file.pdf',
          source_url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
          canonical_url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
          standard_file_id: 'file-1',
          content_hash: 'a'.repeat(64),
        },
      }),
    ),
    http.get(`${BASE}/papers/:paperId/questions`, () => HttpResponse.json({ items: [] })),
    http.get(`${BASE}/papers/:paperId/processing-history`, () =>
      HttpResponse.json({ items: [] }),
    ),
    http.get(`${BASE}/papers/:paperId/audit-events`, () => HttpResponse.json({ items: [] })),
  )
})

describe('paper library listing', () => {
  it('renders one detailed row per paper with source, metadata, question count and Shanghai entry time', async () => {
    render(<PaperLibrary />)

    const list = await screen.findByRole('region', { name: '试卷列表' })
    expect(within(list).getByRole('heading', { name: '2026年徐汇期末' })).toBeVisible()
    expect(list).toHaveTextContent('组卷网')
    expect(list).toHaveTextContent(/source-file\.pdf|组卷网页面标题/)
    // 已有考试元数据仍然可见：年份、地区、考试类型。
    expect(list).toHaveTextContent('2026年')
    expect(list).toHaveTextContent('徐汇')
    expect(list).toHaveTextContent('期末')
    expect(list).toHaveTextContent('20 道题')
    // created_at 是 UTC 零点，上海时间应为同日 08:00。
    expect(list.textContent).toContain('08:00')
    expect(list.textContent).not.toContain('00:00')
  })

  it('keeps long titles and source labels inside the page without breaking the layout', async () => {
    const longTitle = `2026年上海市徐汇区高三数学期末质量抽查试卷${'（完整版）'.repeat(20)}`
    const longSource = `source-${'a'.repeat(200)}.pdf`
    server.use(
      http.get(`${BASE}/papers`, () =>
        HttpResponse.json(pageOf([{ ...paper, paper_title: longTitle, source_title: null, original_filename: longSource }])),
      ),
    )
    render(<PaperLibrary />)

    const list = await screen.findByRole('region', { name: '试卷列表' })
    expect(list).toHaveTextContent(longTitle)
    expect(list).toHaveTextContent(longSource)
    // 长文本必须允许换行，不能靠撑宽容器显示。
    const wrappable = Array.from(list.querySelectorAll('h2, p')).filter(
      (node) => (node.textContent || '').includes('（完整版）') || (node.textContent || '').includes('source-'),
    )
    expect(wrappable.length).toBeGreaterThan(0)
    for (const node of wrappable) {
      expect(node.className).toMatch(/break-words|overflow-wrap|anywhere/)
    }
  })

  it('falls back to the source title when the uploaded file name is absent', async () => {
    server.use(
      http.get(`${BASE}/papers`, () =>
        HttpResponse.json(pageOf([{ ...paper, source_provider: 'local_upload', original_filename: null }])),
      ),
    )
    render(<PaperLibrary />)

    const list = await screen.findByRole('region', { name: '试卷列表' })
    expect(list).toHaveTextContent('组卷网页面标题')
    expect(list).toHaveTextContent('PDF 上传')
  })

  it('shows a dash instead of an invalid or missing entry time', async () => {
    server.use(
      http.get(`${BASE}/papers`, () =>
        HttpResponse.json(pageOf([{ ...paper, created_at: null as unknown as string }])),
      ),
    )
    render(<PaperLibrary />)

    const list = await screen.findByRole('region', { name: '试卷列表' })
    expect(list).toHaveTextContent('—')
  })

  it('requests the default created_at desc sort on the first load', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    render(<PaperLibrary />)

    await screen.findByRole('region', { name: '试卷列表' })
    expect(requests[0].get('sort_by')).toBe('created_at')
    expect(requests[0].get('sort_order')).toBe('desc')
    expect(requests[0].get('page')).toBe('1')
  })

  it('maps the four sort options to the fixed sort_by/sort_order contract', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByRole('region', { name: '试卷列表' })

    const select = sortSelect()
    const options = within(select).getAllByRole('option')
    expect(options).toHaveLength(4)

    const combos = new Set<string>()
    for (const option of options) {
      const before = requests.length
      await user.selectOptions(select, option)
      await waitFor(() => expect(requests.length).toBeGreaterThan(before))
      const params = requests[requests.length - 1]
      combos.add(`${params.get('sort_by')}:${params.get('sort_order')}`)
      // 排序变化必须回到第 1 页重新请求。
      expect(params.get('page')).toBe('1')
    }
    expect(combos).toEqual(new Set(['created_at:desc', 'created_at:asc', 'name:asc', 'name:desc']))
  })

  it('applies keyword, source and Shanghai closed-open day range filters', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    const { container } = render(<PaperLibrary />)
    await screen.findByRole('region', { name: '试卷列表' })

    const dates = dateInputs(container)
    expect(dates).toHaveLength(2)
    await user.type(screen.getByLabelText('搜索试卷'), '徐汇')
    await user.selectOptions(sourceSelect(), 'local_upload')
    fireEvent.change(dates[0], { target: { value: '2026-10-01' } })
    fireEvent.change(dates[1], { target: { value: '2026-10-02' } })
    await user.click(screen.getByRole('button', { name: '搜索' }))

    await waitFor(() => expect(requests.length).toBeGreaterThan(1))
    const params = requests[requests.length - 1]
    expect(params.get('q')).toBe('徐汇')
    expect(params.get('source')).toBe('local_upload')
    // 上海 2026-10-01 00:00 起、2026-10-03 00:00 止（结束日次日）。
    expect(params.get('created_from')).toMatch(/^2026-09-30T16:00:00(\.000)?Z$/)
    expect(params.get('created_to')).toMatch(/^2026-10-02T16:00:00(\.000)?Z$/)
  })

  it('supports a single-sided entry date range', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    const { container } = render(<PaperLibrary />)
    await screen.findByRole('region', { name: '试卷列表' })

    const dates = dateInputs(container)
    expect(dates).toHaveLength(2)
    fireEvent.change(dates[0], { target: { value: '2026-10-01' } })
    await user.click(screen.getByRole('button', { name: '搜索' }))

    await waitFor(() => expect(requests.length).toBeGreaterThan(1))
    const params = requests[requests.length - 1]
    expect(params.get('created_from')).toMatch(/^2026-09-30T16:00:00(\.000)?Z$/)
    expect(params.get('created_to')).toBeNull()
  })

  it('rejects a reversed entry date range without sending a request', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    const { container } = render(<PaperLibrary />)
    await screen.findByRole('region', { name: '试卷列表' })
    const before = requests.length

    const dates = dateInputs(container)
    expect(dates).toHaveLength(2)
    fireEvent.change(dates[0], { target: { value: '2026-10-05' } })
    fireEvent.change(dates[1], { target: { value: '2026-10-01' } })
    await user.click(screen.getByRole('button', { name: '搜索' }))

    expect(await screen.findByRole('alert')).toBeVisible()
    expect(requests).toHaveLength(before)
  })

  it('clears filters immediately while keeping the current sort', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    const { container } = render(<PaperLibrary />)
    await screen.findByRole('region', { name: '试卷列表' })

    await selectSort(user, 'name:asc')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    await user.type(screen.getByLabelText('搜索试卷'), '徐汇')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[requests.length - 1].get('q')).toBe('徐汇'))

    const form = screen.getByLabelText('搜索试卷').closest('form') as HTMLElement
    const reset = within(form).getByRole('button', { name: /清空|重置/ })
    await user.click(reset)

    await waitFor(() => expect(requests[requests.length - 1].get('q')).toBeNull())
    const params = requests[requests.length - 1]
    expect(params.get('created_from')).toBeNull()
    expect(params.get('created_to')).toBeNull()
    expect(params.get('source')).toBeNull()
    expect(params.get('sort_by')).toBe('name')
    expect(screen.getByLabelText('搜索试卷')).toHaveValue('')
    expect(dateInputs(container).every((input) => input.value === '')).toBe(true)
  })

  it('pages with the applied filters instead of the unsubmitted drafts', async () => {
    const requests = trackListRequests((params) => {
      const page = Number(params.get('page') || '1')
      return pageOf([{ ...paper, id: `paper-${page}`, paper_title: page === 1 ? paper.paper_title : '第 21 张试卷' }], 21, page)
    })
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByText('2026年徐汇期末')

    await user.type(screen.getByLabelText('搜索试卷'), '徐汇')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[requests.length - 1].get('q')).toBe('徐汇'))

    // 输入框里的草稿没有提交，翻页必须沿用已应用的筛选。
    await user.type(screen.getByLabelText('搜索试卷'), '尚未提交')
    await user.click(screen.getByRole('button', { name: '下一页' }))

    await screen.findByText('第 21 张试卷')
    const params = requests[requests.length - 1]
    expect(params.get('page')).toBe('2')
    expect(params.get('q')).toBe('徐汇')
    expect(screen.getByLabelText('搜索试卷')).toHaveValue('徐汇尚未提交')
  })

  it('distinguishes the applied conditions from an unsubmitted draft', async () => {
    trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByRole('region', { name: '试卷列表' })

    expect(screen.getByText(/已应用：全部试卷/)).toBeVisible()
    expect(screen.queryByText(/未应用的修改/)).not.toBeInTheDocument()

    await user.type(screen.getByLabelText('搜索试卷'), '徐汇')
    expect(await screen.findByText(/未应用的修改/)).toBeVisible()

    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(screen.getByText(/已应用：关键词“徐汇”/)).toBeVisible())
    expect(screen.queryByText(/未应用的修改/)).not.toBeInTheDocument()
  })

  it('does not send the unsubmitted keyword when only the sort changes', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByText('2026年徐汇期末')

    await user.type(screen.getByLabelText('搜索试卷'), '尚未提交')
    await selectSort(user, 'name:asc')

    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    expect(requests[requests.length - 1].get('q')).toBeNull()
  })

  it('returns to page 1 and clears the page selection when the sort changes', async () => {
    trackListRequests((params) => {
      const page = Number(params.get('page') || '1')
      return pageOf([{ ...paper, id: `paper-${page}`, paper_title: page === 1 ? paper.paper_title : '第 21 张试卷' }], 21, page)
    })
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByText('2026年徐汇期末')

    await user.click(screen.getByRole('button', { name: '下一页' }))
    await screen.findByText('第 21 张试卷')
    await user.click(screen.getByRole('button', { name: '批量删除' }))
    await user.click(screen.getByRole('checkbox', { name: '选择试卷 第 21 张试卷' }))
    expect(screen.getByText('已选 1 / 本页 1 张')).toBeVisible()

    await selectSort(user, 'name:asc')

    expect(await screen.findByText('2026年徐汇期末')).toBeVisible()
    expect(screen.getByText('已选 0 / 本页 1 张')).toBeVisible()
    expect(screen.getByRole('checkbox', { name: '选择试卷 2026年徐汇期末' })).not.toBeChecked()
  })

  it('retries the corrected page after deleting the last row of the last page and failing to refresh', async () => {
    let failRefresh = false
    const requests = trackListRequests((params) => {
      if (failRefresh) {
        return HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'refresh failed' } }, { status: 500 })
      }
      const page = Number(params.get('page') || '1')
      const items = page === 2
        ? [{ ...paper, id: 'paper-21', paper_title: '第 21 张试卷' }]
        : [{ ...paper, id: `paper-${page}` }]
      return pageOf(items, 21, page)
    })
    server.use(
      http.post(`${BASE}/papers/batch-delete`, () => HttpResponse.json({
        deleted_count: 1,
        failed_count: 0,
        results: [{ paper_id: 'paper-21', status: 'deleted' }],
      })),
    )
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByText('2026年徐汇期末')

    await user.click(screen.getByRole('button', { name: '下一页' }))
    await screen.findByText('第 21 张试卷')
    await user.click(screen.getByRole('button', { name: '批量删除' }))
    await user.click(screen.getByRole('checkbox', { name: '选择试卷 第 21 张试卷' }))
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }))

    failRefresh = true
    await user.click(screen.getByRole('button', { name: '确认删除' }))

    // 刷新失败：已删除行不复活，且明确提示未更新。
    expect(await screen.findByRole('alert')).toHaveTextContent('列表未更新')
    expect(screen.queryByText('第 21 张试卷')).not.toBeInTheDocument()

    failRefresh = false
    await user.click(screen.getByRole('button', { name: '重试当前列表' }))

    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    // 末页被删空后重试必须回到校正后的第 1 页，而不是再请求空的第 2 页。
    expect(requests[requests.length - 1].get('page')).toBe('1')
    expect(screen.getByText('2026年徐汇期末')).toBeVisible()
  })

  it('keeps the applied data, reports the failure and retries on the next search', async () => {
    let fail = false
    const requests = trackListRequests(() => (fail
      ? HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'list failed' } }, { status: 500 })
      : pageOf([paper])))
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByText('2026年徐汇期末')

    fail = true
    await user.click(screen.getByRole('button', { name: '搜索' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('列表未更新')
    // 失败时保留上次成功加载的数据，也不显示「还没有试卷」。
    expect(screen.getByText('2026年徐汇期末')).toBeVisible()
    expect(screen.queryByRole('heading', { name: '还没有试卷' })).not.toBeInTheDocument()

    fail = false
    await user.click(screen.getByRole('button', { name: '重试当前列表' }))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    expect(screen.getByText('2026年徐汇期末')).toBeVisible()
    expect(requests[requests.length - 1].get('sort_by')).toBe('created_at')
    expect(requests[requests.length - 1].get('sort_order')).toBe('desc')
  })

  it('never issues a second list request while one is pending, so a late response cannot overwrite a newer one', async () => {
    const gate = Promise.withResolvers<void>()
    const requests: URLSearchParams[] = []
    server.use(
      http.get(`${BASE}/papers`, async ({ request }) => {
        requests.push(new URL(request.url).searchParams)
        await gate.promise
        return HttpResponse.json(pageOf([paper]))
      }),
    )
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await waitFor(() => expect(requests).toHaveLength(1))

    // 在途期间所有会改变列表条件的入口都被禁用，无法产生第二次请求。
    expect(screen.getByRole('button', { name: /搜索/ })).toBeDisabled()
    expect(sortSelect()).toBeDisabled()
    expect(screen.getByLabelText('搜索试卷')).toBeDisabled()
    await user.click(sortSelect())
    await user.click(screen.getByRole('button', { name: /搜索/ }))
    expect(requests).toHaveLength(1)

    gate.resolve()
    expect(await screen.findByText('2026年徐汇期末')).toBeVisible()
    expect(requests).toHaveLength(1)
  })

  it('disables filter, sort and paging controls while the list request is in flight', async () => {
    const gate = Promise.withResolvers<void>()
    server.use(
      http.get(`${BASE}/papers`, async () => {
        await gate.promise
        return HttpResponse.json(pageOf([paper]))
      }),
    )
    const { container } = render(<PaperLibrary />)

    try {
      await waitFor(() => expect(sortSelect()).toBeDisabled())
      expect(sourceSelect()).toBeDisabled()
      expect(screen.getByLabelText('搜索试卷')).toBeDisabled()
      expect(screen.getByRole('button', { name: '搜索' })).toBeDisabled()
      expect(dateInputs(container).every((input) => input.disabled)).toBe(true)
      // 加载中不允许切换排序，避免用未就绪的数据触发新请求。
      expect(sortSelect()).toHaveValue('created_at:desc')
      expect(screen.getByLabelText('正在加载试卷')).toBeVisible()
    } finally {
      gate.resolve()
    }
    expect(await screen.findByText('2026年徐汇期末')).toBeVisible()
  })

  it('keeps the in-progress deletion when Escape is pressed', async () => {
    const gate = Promise.withResolvers<void>()
    server.use(
      http.post(`${BASE}/papers/batch-delete`, async () => {
        await gate.promise
        return HttpResponse.json({
          deleted_count: 1,
          failed_count: 0,
          results: [{ paper_id: 'paper-1', status: 'deleted' }],
        })
      }),
    )
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByText('2026年徐汇期末')

    await user.click(screen.getByRole('button', { name: '批量删除' }))
    await user.click(screen.getByRole('checkbox', { name: '选择试卷 2026年徐汇期末' }))
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }))
    await user.click(screen.getByRole('button', { name: '确认删除' }))

    try {
      await waitFor(() => expect(screen.getByRole('dialog', { name: '删除所选试卷？' })).toBeVisible())
      fireEvent.keyDown(window, { key: 'Escape' })
      expect(screen.getByRole('dialog', { name: '删除所选试卷？' })).toBeVisible()
      expect(screen.getByText('已选 1 / 本页 1 张')).toBeVisible()
    } finally {
      gate.resolve()
    }
    expect(await screen.findByRole('status', { name: '删除结果' })).toHaveTextContent('已删除 1 张试卷')
  })

  it('deletes only through the mocked batch endpoint and refreshes with applied filters', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const deleteCalls: string[][] = []
    server.use(
      http.post(`${BASE}/papers/batch-delete`, async ({ request }) => {
        const body = (await request.json()) as { paper_ids: string[] }
        deleteCalls.push(body.paper_ids)
        return HttpResponse.json({
          deleted_count: 1,
          failed_count: 0,
          results: [{ paper_id: 'paper-1', status: 'deleted' }],
        })
      }),
    )
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByText('2026年徐汇期末')

    await user.type(screen.getByLabelText('搜索试卷'), '徐汇')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(requests[requests.length - 1].get('q')).toBe('徐汇'))

    await user.click(screen.getByRole('button', { name: '批量删除' }))
    await user.click(screen.getByRole('checkbox', { name: '选择试卷 2026年徐汇期末' }))
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }))
    await user.click(screen.getByRole('button', { name: '确认删除' }))

    expect(await screen.findByRole('status', { name: '删除结果' })).toHaveTextContent('已删除 1 张试卷')
    expect(deleteCalls).toEqual([['paper-1']])
    // 删除后的刷新仍使用已应用的筛选，而不是清空条件。
    expect(requests[requests.length - 1].get('q')).toBe('徐汇')
  })
})

describe('paper library and detail', () => {
  it('shows only available source-label fields', async () => {
    render(<PaperDetail paperId="paper-1" />)

    expect(await screen.findByText('2026年 · 徐汇 · 期末')).toBeVisible()
    expect(screen.queryByText('来源未知')).not.toBeInTheDocument()
  })

  it('renders repeated formal questions from different source positions without duplicate keys', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    server.use(
      http.get(`${BASE}/papers/:paperId/questions`, () => HttpResponse.json({ items: [
        {
          question_id: 'question-shared', question_number: 1, source_order: 1, question_no: '1',
          question_type: 'choice', stem_text: '第一个来源位置', quality_status: 'active',
          candidate_id: 'candidate-1', candidate_status: 'approved', duplicate_of_question_id: null,
        },
        {
          question_id: 'question-shared', question_number: 1, source_order: 2, question_no: '2',
          question_type: 'choice', stem_text: '第二个来源位置', quality_status: 'active',
          candidate_id: 'candidate-2', candidate_status: 'duplicate', duplicate_of_question_id: 'question-shared',
        },
      ] })),
    )

    render(<PaperDetail paperId="paper-1" />)

    expect(await screen.findByText('第一个来源位置')).toBeVisible()
    expect(screen.getByText('第二个来源位置')).toBeVisible()
    expect(consoleError.mock.calls.some(([message]) => String(message).includes('same key'))).toBe(false)
    consoleError.mockRestore()
  })

  it('keeps local metadata edits when the backend reports a version conflict', async () => {
    server.use(
      http.patch(`${BASE}/papers/:paperId`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'VERSION_CONFLICT',
              message: 'Paper version conflict',
              request_id: 'request-1',
            },
          },
          { status: 409 },
        ),
      ),
    )
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" />)
    const title = await screen.findByLabelText('试卷标题')

    await user.clear(title)
    await user.type(title, '本地修改后的标题')
    await user.click(screen.getByRole('button', { name: '保存试卷信息' }))

    expect(await screen.findByText('数据已被其他操作更新，请刷新后重试。')).toBeVisible()
    await waitFor(() => expect(screen.getByLabelText('试卷标题')).toHaveValue('本地修改后的标题'))
    expect(screen.getByRole('button', { name: '刷新最新数据' })).toBeVisible()
  })

  it('loads later pages instead of stopping at the first twenty papers', async () => {
    const secondPaper = { ...paper, id: 'paper-2', paper_title: '第 21 张试卷' }
    server.use(
      http.get(`${BASE}/papers`, ({ request }) => {
        const page = Number(new URL(request.url).searchParams.get('page') || '1')
        return HttpResponse.json(pageOf([page === 1 ? paper : secondPaper], 21, page))
      }),
    )
    const user = userEvent.setup()
    render(<PaperLibrary />)

    await screen.findByText('2026年徐汇期末')
    await user.click(screen.getByRole('button', { name: '下一页' }))

    expect(await screen.findByText('第 21 张试卷')).toBeVisible()
    expect(screen.getByText('第 2 / 2 页 · 共 21 条')).toBeVisible()
  })

  it('keeps a missing subject visibly empty', async () => {
    server.use(
      http.get(`${BASE}/papers/:paperId`, () =>
        HttpResponse.json({ ...paper, subject: null, source_info: null }),
      ),
    )
    render(<PaperDetail paperId="paper-1" />)

    expect(await screen.findByLabelText('学科')).toHaveValue('')
    expect(within(screen.getByLabelText('学科')).getByRole('option', { name: '未填写' })).toBeVisible()
  })

  it('exposes question, PDF, audit, and administrator cleanup entry points', async () => {
    let cleaned = false
    const current = {
      id: 'job-current', job_type: 'initial_import', status: 'succeeded', stage: 'routing',
      progress: 1, error_code: null, parent_job_id: null, is_current_result: true,
      started_at: null, finished_at: null, created_at: '2026-07-12T00:00:00Z',
    }
    const historical = { ...current, id: 'job-old', status: 'failed', is_current_result: false }
    server.use(
      http.get(`${BASE}/papers/:paperId/questions`, () => HttpResponse.json({ items: [{
        question_id: 'question-1', question_number: 1, source_order: 1, question_no: '1',
        question_type: 'choice', stem_text: '可跳转题目', quality_status: 'active',
        candidate_id: null, candidate_status: null, duplicate_of_question_id: null,
      }] })),
      http.get(`${BASE}/papers/:paperId/processing-history`, () =>
        HttpResponse.json({ items: cleaned ? [current] : [current, historical] }),
      ),
      http.get(`${BASE}/papers/:paperId/audit-events`, () => HttpResponse.json({ items: [{
        id: 'audit-1', action: 'paper.updated', actor_user_id: null, actor_role: 'admin',
        changes: null, reason: '修正标题', evidence: null, created_at: '2026-07-12T00:00:00Z',
      }] })),
      http.delete(`${BASE}/papers/:paperId/historical-results`, () => {
        cleaned = true
        return HttpResponse.json({ deleted: { import_jobs: 1 } })
      }),
    )
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" user={{ name: '管理员', role: 'admin' }} />)

    expect(await screen.findByRole('link', { name: '可跳转题目' })).toHaveAttribute('href', '/questions/question-1?fromPaper=paper-1')
    expect(screen.getByRole('link', { name: '打开标准 PDF' })).toHaveAttribute('href', '/api/v1/papers/paper-1/standard-pdf')
    await user.click(screen.getByRole('tab', { name: '审计记录' }))
    expect(screen.getByText('paper.updated')).toBeVisible()
    expect(screen.getByText('修正标题')).toBeVisible()

    await user.click(screen.getByRole('tab', { name: '处理记录' }))
    await user.click(screen.getByRole('button', { name: '清理全部历史结果' }))
    await user.click(screen.getByRole('button', { name: '确认清理' }))
    await waitFor(() => expect(cleaned).toBe(true))
    expect(screen.queryByRole('button', { name: '清理全部历史结果' })).not.toBeInTheDocument()
  })

  it('hides historical deletion controls from a regular user', async () => {
    server.use(
      http.get(`${BASE}/papers/:paperId/processing-history`, () => HttpResponse.json({ items: [{
        id: 'job-old', job_type: 'initial_import', status: 'failed', stage: 'routing',
        progress: 0.5, error_code: 'FAILED', parent_job_id: null, is_current_result: false,
        started_at: null, finished_at: null, created_at: '2026-07-12T00:00:00Z',
      }] })),
    )
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" user={{ name: '普通用户', role: 'user' }} />)

    await user.click(await screen.findByRole('tab', { name: '处理记录' }))
    expect(screen.queryByRole('button', { name: '删除结果' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '清理全部历史结果' })).not.toBeInTheDocument()
  })

  it('keeps the core detail available when audit loading fails', async () => {
    server.use(
      http.get(`${BASE}/papers/:paperId/audit-events`, () =>
        HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'audit unavailable' } }, { status: 500 }),
      ),
    )
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" />)

    expect(await screen.findByRole('heading', { name: '2026年徐汇期末' })).toBeVisible()
    await user.click(screen.getByRole('tab', { name: '审计记录' }))
    expect(screen.getByText('操作失败，请稍后重试。')).toBeVisible()
  })
})
