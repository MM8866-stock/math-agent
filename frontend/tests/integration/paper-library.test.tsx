// 模块职责：前端自动化测试（frontend/tests/integration/paper-library.test.tsx）。

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render, renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse, type JsonBodyType } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { PaperDetail } from '@/features/papers/PaperDetail'
import { PaperLibrary } from '@/features/papers/PaperLibrary'
import { server } from '../msw/server'


/**
 * 展开「整卷浏览」页签。试卷详情默认落在逐题阅读页，整卷列表用例显式切换，
 * 不依赖 PaperDetail 的默认页签选择。
 */
async function openWholePaperTab(user: ReturnType<typeof userEvent.setup>) {
  const tab = await screen.findByRole('tab', { name: '整卷浏览' })
  if (tab.getAttribute('aria-selected') !== 'true') await user.click(tab)
}

/**
 * 展开试卷信息编辑表单，避免依赖默认页签是否顺带展开编辑态。
 */
async function openMetadataForm(user: ReturnType<typeof userEvent.setup>) {
  const toggle = await screen.findByRole('button', { name: /编辑试卷信息|收起试卷信息/ })
  if (toggle.getAttribute('aria-expanded') === 'false') await user.click(toggle)
}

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

/** 点击字段按钮触发排序；默认用鼠标点击，键盘路径另有专门用例。 */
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
  it('applies the subject and grade encoded in an English library link together', async () => {
    const initial = window.location.href
    const requests = trackListRequests(() => pageOf([]))
    try {
      window.history.replaceState(null, '', '/papers?subject=english&grade=高三')
      render(<PaperLibrary />)
      await waitForListReady()
      expect(requests.at(-1)?.get('subject')).toBe('english')
      expect(requests.at(-1)?.get('grade')).toBe('高三')
    } finally {
      window.history.replaceState(null, '', initial)
    }
  })

  it('renders one detailed row per paper with source, metadata, question count and Shanghai entry time', async () => {
    render(<PaperLibrary />)

    const list = await waitForListReady()
    expect(within(list).getByRole('heading', { name: '2026年徐汇期末' })).toBeVisible()
    expect(list).toHaveTextContent('组卷网')
    // 已有考试元数据仍然可见：年份、地区、考试类型。
    expect(list).toHaveTextContent('2026年')
    expect(list).toHaveTextContent('徐汇')
    expect(list).toHaveTextContent('期末')
    expect(list).toHaveTextContent('20 道题')
    // created_at 是 UTC 零点，上海时间应为同日 08:00。
    expect(list.textContent).toContain('08:00')
    expect(list.textContent).not.toContain('00:00')
  })

  it('never renders the uploaded file name or the source page title', async () => {
    const pastedUuid = '8f14e45f-ceea-467a-9c1e-1b7c3a5d9e02'
    server.use(
      http.get(`${BASE}/papers`, () =>
        HttpResponse.json(pageOf([{
          ...paper,
          paper_title: '本地上传试卷',
          source_provider: 'local_upload',
          source_title: '组卷网页面标题',
          original_filename: `${pastedUuid}.pdf`,
        }])),
      ),
    )
    const { container } = render(<PaperLibrary />)

    const list = await waitForListReady()
    expect(list).toHaveTextContent('PDF 上传')
    // 文件名与来源标题都不得出现在可见文本或 title 属性里。
    expect(list).not.toHaveTextContent(pastedUuid)
    expect(list).not.toHaveTextContent('组卷网页面标题')
    expect(container.innerHTML).not.toContain(pastedUuid)
    expect(container.innerHTML).not.toContain('组卷网页面标题')
  })

  it('labels a provider outside the two known channels as 其他来源', async () => {
    server.use(
      http.get(`${BASE}/papers`, () =>
        HttpResponse.json(pageOf([{ ...paper, source_provider: 'future_channel' }])),
      ),
    )
    render(<PaperLibrary />)

    const list = await waitForListReady()
    expect(list).toHaveTextContent('其他来源')
  })

  it('keeps a long paper title inside the row without breaking the layout', async () => {
    const longTitle = `2026年上海市徐汇区高三数学期末质量抽查试卷${'（完整版）'.repeat(20)}`
    server.use(
      http.get(`${BASE}/papers`, () => HttpResponse.json(pageOf([{ ...paper, paper_title: longTitle }]))),
    )
    render(<PaperLibrary />)

    const list = await waitForListReady()
    expect(list).toHaveTextContent(longTitle)
    // 长标题必须允许换行，不能靠撑宽容器显示。
    const heading = within(list).getByRole('heading', { name: longTitle })
    expect(heading.className).toMatch(/break-words|overflow-wrap|anywhere/)
  })

  it('shows a dash instead of an invalid or missing entry time', async () => {
    server.use(
      http.get(`${BASE}/papers`, () =>
        HttpResponse.json(pageOf([{ ...paper, created_at: null as unknown as string }])),
      ),
    )
    render(<PaperLibrary />)

    const list = await waitForListReady()
    expect(list).toHaveTextContent('—')
  })

  it('requests the default created_at desc sort on the first load', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    render(<PaperLibrary />)

    await waitForListReady()
    expect(requests[0].get('sort_by')).toBe('created_at')
    expect(requests[0].get('sort_order')).toBe('desc')
    expect(requests[0].get('page')).toBe('1')
  })

  it('exposes the current and next direction of both sort fields accessibly', async () => {
    trackListRequests(() => pageOf([paper]))
    render(<PaperLibrary />)
    await waitForListReady()

    // 默认入库时间由新到旧：当前字段标记方向，另一字段标记为可升序。
    expect(sortDirection('入库时间')).toBe('desc')
    expect(sortState('入库时间').next).toBe('asc')
    expect(sortState('名称').current).toBe('none')
    expect(sortState('名称').next).toBe('asc')
    expect(sortFieldButton('名称')).toBeEnabled()
  })

  it('switches field with the documented default direction and toggles on repeat clicks', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await waitForListReady()

    // 切到名称默认升序。
    await clickSortField(user, '名称')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('asc')
    expect(requests[requests.length - 1].get('page')).toBe('1')
    expect(sortDirection('名称')).toBe('asc')

    // 再点同一字段翻转方向。
    await clickSortField(user, '名称')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_order')).toBe('desc'))
    expect(requests[requests.length - 1].get('sort_by')).toBe('name')
    expect(requests[requests.length - 1].get('page')).toBe('1')
    expect(sortDirection('名称')).toBe('desc')

    // 切回入库时间默认降序，而不是沿用名称的方向。
    await clickSortField(user, '入库时间')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('created_at'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('desc')
    expect(requests[requests.length - 1].get('page')).toBe('1')
    expect(sortDirection('入库时间')).toBe('desc')

    // 同一字段再点一次得到升序，四向组合齐备。
    await clickSortField(user, '入库时间')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_order')).toBe('asc'))
    expect(requests[requests.length - 1].get('sort_by')).toBe('created_at')
  })

  it('activates sorting from the keyboard with Enter and Space', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await waitForListReady()

    sortFieldButton('名称').focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('asc')

    sortFieldButton('入库时间').focus()
    await user.keyboard(' ')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('created_at'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('desc')
  })

  it('still allows switching sort fields when the list is empty or the request failed', async () => {
    let fail = false
    const requests = trackListRequests(() => (fail
      ? HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'list failed' } }, { status: 500 })
      : pageOf([])))
    const user = userEvent.setup()
    render(<PaperLibrary />)
    await screen.findByText('还没有试卷')

    await clickSortField(user, '名称')
    await waitFor(() => expect(requests[requests.length - 1].get('sort_by')).toBe('name'))
    expect(requests[requests.length - 1].get('sort_order')).toBe('asc')

    fail = true
    await clickSortField(user, '入库时间')
    expect(await screen.findByRole('alert')).toHaveTextContent('列表未更新')
    // 失败后仍可继续切换排序字段。
    expect(sortFieldButton('名称')).toBeEnabled()
    expect(requests[requests.length - 1].get('sort_by')).toBe('created_at')
  })

  it('applies keyword, source and Shanghai closed-open day range filters', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    const { container } = render(<PaperLibrary />)
    await waitForListReady()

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
    await waitForListReady()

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
    await waitForListReady()
    const before = requests.length

    const dates = dateInputs(container)
    expect(dates).toHaveLength(2)
    fireEvent.change(dates[0], { target: { value: '2026-10-05' } })
    fireEvent.change(dates[1], { target: { value: '2026-10-01' } })
    await user.click(screen.getByRole('button', { name: '搜索' }))

    expect(await screen.findByRole('alert')).toBeVisible()
    expect(requests).toHaveLength(before)
  })

  it('shows no timezone or end-day-inclusive explanatory copy', async () => {
    trackListRequests(() => pageOf([paper]))
    const { container } = render(<PaperLibrary />)
    await waitForListReady()

    const text = container.textContent || ''
    expect(text).not.toContain('北京时间')
    expect(text).not.toContain('Asia/Shanghai')
    expect(text).not.toContain('结束日期包含当天')
  })

  it('keeps the date error description wired to a real element and the range logic unchanged', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    const { container } = render(<PaperLibrary />)
    await waitForListReady()
    const before = requests.length

    const dates = dateInputs(container)
    expect(dates).toHaveLength(2)
    // 未出错时 aria-describedby 不能指向不存在的元素。
    for (const input of dates) {
      const describedBy = input.getAttribute('aria-describedby')
      if (describedBy) {
        for (const id of describedBy.split(/\s+/)) {
          expect(container.querySelector(`#${id}`), `aria-describedby 指向不存在的 #${id}`).not.toBeNull()
        }
      }
    }

    fireEvent.change(dates[0], { target: { value: '2026-10-05' } })
    fireEvent.change(dates[1], { target: { value: '2026-10-01' } })
    await user.click(screen.getByRole('button', { name: '搜索' }))

    const alert = await screen.findByRole('alert')
    expect(requests).toHaveLength(before)
    // 出错时 aria-describedby 必须指向真实存在的错误元素。
    for (const input of dateInputs(container)) {
      const describedBy = input.getAttribute('aria-describedby')
      expect(describedBy).toBeTruthy()
      for (const id of describedBy!.split(/\s+/)) {
        expect(container.querySelector(`#${id}`), `aria-describedby 指向不存在的 #${id}`).not.toBeNull()
      }
    }
    expect(alert.id).toBeTruthy()
  })

  it('clears filters immediately while keeping the current sort', async () => {
    const requests = trackListRequests(() => pageOf([paper]))
    const user = userEvent.setup()
    const { container } = render(<PaperLibrary />)
    await waitForListReady()

    await clickSortField(user, '名称')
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
    await waitForListReady()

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
    await clickSortField(user, '名称')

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

    await clickSortField(user, '名称')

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
    expect(sortFieldButton('入库时间')).toBeDisabled()
    expect(sortFieldButton('名称')).toBeDisabled()
    expect(screen.getByLabelText('搜索试卷')).toBeDisabled()
    await user.click(sortFieldButton('名称'))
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
      await waitFor(() => expect(sortFieldButton('入库时间')).toBeDisabled())
      expect(sourceSelect()).toBeDisabled()
      expect(screen.getByLabelText('搜索试卷')).toBeDisabled()
      expect(screen.getByRole('button', { name: '搜索' })).toBeDisabled()
      expect(dateInputs(container).every((input) => input.disabled)).toBe(true)
      // 加载中不允许切换排序，避免用未就绪的数据触发新请求。
      expect(sortFieldButton('名称')).toBeDisabled()
      expect(sortDirection('入库时间')).toBe('desc')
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
  it('opens exact paper occurrence for each solution view, even when one question is reused', async () => {
    const items = ['source-1', 'source-2', null].map((id, index) => ({
      question_id: 'q-1', question_number: 10231, source_order: index + 1, question_no: String(index + 1),
      question_type: 'choice', stem_text: '同一正式题', quality_status: 'active',
      candidate_id: `candidate-${index}`, candidate_status: 'approved', duplicate_of_question_id: null,
      has_zjw_annotated_source: true, solution_source_id: id,
    }))
    server.use(http.get(`${BASE}/papers/:paperId/questions`, () => HttpResponse.json({ items })))
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" />)
    await openWholePaperTab(user)
    for (const [label, view] of [['原解析（组卷网）', 'original'], ['AI 生成解析', 'ai']]) {
      const links = await screen.findAllByRole('link', { name: label })
      expect(links).toHaveLength(3)
      links.forEach((link, index) => {
        const url = new URL((link as HTMLAnchorElement).href)
        expect(url.pathname).toBe('/questions/q-1')
        expect(url.searchParams.get('fromPaper')).toBe('paper-1')
        expect(url.searchParams.get('solutionView')).toBe(view)
        expect(url.searchParams.get('solutionSourceId')).toBe(items[index].solution_source_id)
        expect(url.searchParams.get('sourceOrder')).toBe(String(index + 1))
      })
    }
  })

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

    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" />)
    await openWholePaperTab(user)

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
    await openMetadataForm(user)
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
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" />)
    await openMetadataForm(user)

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
    render(<PaperDetail paperId="paper-1" />)
    await openWholePaperTab(user)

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
    renderWithAuth(<PaperDetail paperId="paper-1" />, testRegularUser)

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
