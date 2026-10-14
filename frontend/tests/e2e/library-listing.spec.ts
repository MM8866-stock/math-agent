// 模块职责：两库详细列表的浏览器端排序/筛选与响应式布局验收（全 mock，不触真实数据）。

import { expect, test, type BrowserContext, type Page } from '@playwright/test'

import type { PaperDto, QuestionDto } from '../../src/lib/api/types'

const longTitle = `2026年上海市徐汇区高三数学期末质量抽查试卷${'（完整版）'.repeat(12)}`
const longStem = `已知函数 $f(x)=x^2+1$，求其取值范围。${'并说明理由，给出完整推导过程。'.repeat(12)}`

const papers: PaperDto[] = [
  {
    id: 'paper-1', paper_title: '2026年徐汇期末', source_provider: 'zjw',
    source_title: '组卷网页面标题', original_filename: null,
    subject: 'math', stage: 'high_school', grade: 'grade_10', semester: null,
    exam_year: 2026, region: '徐汇', exam_type: '期末', source_citation: '2026年徐汇期末',
    question_count: 20, current_result_job_id: 'job-1', version: 1,
    created_at: '2026-07-12T00:00:00Z', updated_at: '2026-07-12T00:00:00Z',
  },
  {
    id: 'paper-2', paper_title: longTitle, source_provider: 'local_upload',
    source_title: '组卷网抓取页面标题', original_filename: '8f14e45f-ceea-467a-9c1e-1b7c3a5d9e02.pdf',
    subject: null, stage: null, grade: null, semester: null,
    exam_year: null, region: null, exam_type: null, source_citation: null,
    question_count: 0, current_result_job_id: 'job-2', version: 1,
    created_at: '2026-07-12T01:30:00Z', updated_at: '2026-07-12T01:30:00Z',
  },
]

const questions: QuestionDto[] = [
  {
    id: 'q-1', question_number: 10231, question_type: 'choice', stem_text: longStem,
    quality_status: 'active', subject: 'math', stage: 'high_school', grade: 'grade_10',
    difficulty_score: null, difficulty_label: null, paper_count: 2, version: 1,
    created_at: '2026-07-12T00:00:00Z', updated_at: '2026-07-12T00:00:00Z',
    sources: [
      { paper_id: 'paper-1', paper_title: '2026年徐汇期末', source_provider: 'zjw' },
      { paper_id: 'paper-2', paper_title: '常用逻辑用语讲义', source_provider: 'local_upload' },
    ],
  },
  {
    id: 'q-2', question_number: 10232, question_type: 'fill_blank', stem_text: '第二道题：求函数最值。',
    quality_status: 'provisional', subject: 'math', stage: 'high_school', grade: 'grade_10',
    difficulty_score: null, difficulty_label: null, paper_count: 0, version: 1,
    created_at: '2026-07-12T02:00:00Z', updated_at: '2026-07-12T02:00:00Z',
    sources: [],
  },
]

/** 记录两库列表请求的查询参数，供排序/筛选契约断言使用。 */
interface Recorded {
  papers: URLSearchParams[]
  questions: URLSearchParams[]
  /** 未登记的 API 调用；非空即说明 mock 缺失，测试结束前必须断言为空。 */
  unexpected: string[]
}

/**
 * 拦截全部 /api/v1 请求，任何未登记的写操作都会被记录并由断言失败暴露。
 * 页面与测试都不允许触碰真实题库数据。
 */
async function mockLibraries(context: BrowserContext): Promise<Recorded> {
  const recorded: Recorded = { papers: [], questions: [], unexpected: [] }

  await context.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace('/api/v1', '')
    const method = request.method()

    if (method === 'GET' && path === '/papers') {
      recorded.papers.push(url.searchParams)
      await route.fulfill({ json: { items: papers, total: papers.length, page: 1, page_size: 20 } })
      return
    }
    if (method === 'GET' && path === '/questions') {
      recorded.questions.push(url.searchParams)
      await route.fulfill({ json: { items: questions, total: questions.length, page: 1, page_size: 20 } })
      return
    }
    if (method === 'GET' && /^\/questions\/[^/]+\/(papers|duplicate-candidates)$/.test(path)) {
      await route.fulfill({ json: { items: [] } })
      return
    }
    recorded.unexpected.push(`${method} ${path}`)
    await route.fulfill({ status: 501, json: { error: { code: 'MOCK_NOT_CONFIGURED', message: 'Unexpected test API' } } })
  })

  return recorded
}

/** 等待列表就绪：region 现在始终渲染，必须等 aria-busy 落地后再断言或交互。 */
async function expectListReady(page: Page, name: '试卷列表' | '题目列表') {
  const list = page.getByRole('region', { name })
  await expect(list).toBeVisible()
  await expect(list).toHaveAttribute('aria-busy', 'false')
  return list
}

/** 断言页面没有横向溢出，且关键文本块允许换行。 */
async function expectNoHorizontalOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
}

test.describe('library detailed listing', () => {
  test('paper library requests the four server-side sorts and applies Shanghai day filters', async ({ context, page }) => {
    const recorded = await mockLibraries(context)
    await page.goto('/papers')

    const list = await expectListReady(page, '试卷列表')
    await expect(list.getByRole('heading', { name: '2026年徐汇期末' })).toBeVisible()
    // 详细字段：来源渠道、考试元数据、题数、上海入库时间。
    await expect(list).toContainText('组卷网')
    await expect(list).toContainText('2026年')
    await expect(list).toContainText('20 道题')
    await expect(list).toContainText('2026-07-12 08:00')
    // 文件名与来源标题都不再显示。
    await expect(list).not.toContainText('组卷网页面标题')
    await expect(list).not.toContainText('8f14e45f-ceea-467a-9c1e-1b7c3a5d9e02')
    // 页面上不再出现时区说明。
    await expect(page.locator('body')).not.toContainText('Asia/Shanghai')
    await expect(page.locator('body')).not.toContainText('结束日期包含当天')

    expect(recorded.papers[0].get('sort_by')).toBe('created_at')
    expect(recorded.papers[0].get('sort_order')).toBe('desc')

    // 字段按钮：入库时间默认降序，点击翻转；名称默认升序，点击再翻转。
    const lastPaper = () => recorded.papers[recorded.papers.length - 1]
    await page.getByRole('button', { name: /^入库时间/ }).click()
    await expect.poll(() => lastPaper().get('sort_order')).toBe('asc')
    expect(lastPaper().get('sort_by')).toBe('created_at')
    expect(lastPaper().get('page')).toBe('1')

    await page.getByRole('button', { name: /^名称/ }).click()
    await expect.poll(() => lastPaper().get('sort_by')).toBe('name')
    expect(lastPaper().get('sort_order')).toBe('asc')
    expect(lastPaper().get('page')).toBe('1')

    await page.getByRole('button', { name: /^名称/ }).click()
    await expect.poll(() => lastPaper().get('sort_order')).toBe('desc')
    expect(lastPaper().get('sort_by')).toBe('name')

    await page.getByLabel('搜索试卷').fill('徐汇')
    await page.getByRole('combobox', { name: /来源/ }).selectOption('local_upload')
    await page.getByLabel('入库开始日期').fill('2026-10-01')
    await page.getByLabel('入库结束日期').fill('2026-10-02')
    await page.getByRole('button', { name: '搜索' }).click()

    await expect.poll(() => recorded.papers[recorded.papers.length - 1].get('q')).toBe('徐汇')
    const applied = recorded.papers[recorded.papers.length - 1]
    expect(applied.get('source')).toBe('local_upload')
    // 上海 2026-10-01 00:00 起、结束日次日 00:00 止（闭开区间）。
    expect(applied.get('created_from')).toBe('2026-09-30T16:00:00.000Z')
    expect(applied.get('created_to')).toBe('2026-10-02T16:00:00.000Z')
    expect(recorded.unexpected).toEqual([])
  })

  test('paper library rejects a reversed day range without issuing a request', async ({ context, page }) => {
    const recorded = await mockLibraries(context)
    await page.goto('/papers')
    // 先等首次加载完成，否则「未新增请求」的计数基线会被在途请求污染。
    await expectListReady(page, '试卷列表')
    const before = recorded.papers.length

    await page.getByLabel('入库开始日期').fill('2026-10-05')
    await page.getByLabel('入库结束日期').fill('2026-10-01')
    await page.getByRole('button', { name: '搜索' }).click()

    await expect(page.getByRole('alert').filter({ hasText: '入库开始日期' })).toBeVisible()
    expect(recorded.papers).toHaveLength(before)
    expect(recorded.unexpected).toEqual([])
  })

  test('paper library clears filters immediately and keeps the applied sort', async ({ context, page }) => {
    const recorded = await mockLibraries(context)
    await page.goto('/papers')
    await expectListReady(page, '试卷列表')

    await page.getByRole('button', { name: /^名称/ }).click()
    await expect.poll(() => recorded.papers[recorded.papers.length - 1].get('sort_by')).toBe('name')
    await page.getByLabel('搜索试卷').fill('徐汇')
    await page.getByRole('button', { name: '搜索' }).click()
    await expect.poll(() => recorded.papers[recorded.papers.length - 1].get('q')).toBe('徐汇')

    await page.getByRole('button', { name: '清空筛选' }).click()

    await expect.poll(() => recorded.papers[recorded.papers.length - 1].get('q')).toBeNull()
    expect(recorded.papers[recorded.papers.length - 1].get('sort_by')).toBe('name')
    await expect(page.getByLabel('搜索试卷')).toHaveValue('')
    expect(recorded.unexpected).toEqual([])
  })

  test('question library shows sources with their own provider and falls back when absent', async ({ context, page }) => {
    const recorded = await mockLibraries(context)
    await page.goto('/questions')

    const list = await expectListReady(page, '题目列表')
    await expect(list).toContainText('10231')
    await expect(list).toContainText('选择题')
    await expect(list).toContainText('已入库')
    await expect(list).toContainText('2 张试卷引用')
    await expect(list).toContainText('2026-07-12 08:00')
    // 同题多卷：只显示完整试卷名，不再显示渠道标签。
    await expect(list).toContainText('2026年徐汇期末')
    await expect(list).toContainText('另有 1 个来源')
    await expect(list).not.toContainText('组卷网')
    await expect(list).not.toContainText('PDF 上传')
    // 无来源题目回退为可读文案，而不是 undefined。
    await expect(list).toContainText('暂无来源')
    await expect(list).not.toContainText('undefined')
    // 页面上不再出现时区说明与题干排序说明。
    await expect(page.locator('body')).not.toContainText('Asia/Shanghai')
    await expect(page.locator('body')).not.toContainText('名称按题干文本排序')

    expect(recorded.questions[0].get('sort_by')).toBe('created_at')
    expect(recorded.questions[0].get('sort_order')).toBe('desc')

    await page.getByRole('button', { name: /^名称/ }).click()
    await expect.poll(() => recorded.questions[recorded.questions.length - 1].get('sort_by')).toBe('name')
    expect(recorded.questions[recorded.questions.length - 1].get('sort_order')).toBe('asc')
    expect(recorded.unexpected).toEqual([])
  })

  test('both libraries keep long text inside the desktop viewport and stay usable', async ({ context, page }, testInfo) => {
    const recorded = await mockLibraries(context)
    await page.setViewportSize({ width: 1280, height: 720 })

    await page.goto('/papers')
    const paperList = await expectListReady(page, '试卷列表')
    await expect(paperList).toContainText('（完整版）')
    // 文件名与来源标题都不再显示，长标题必须允许换行。
    await expect(paperList).not.toContainText('8f14e45f-ceea-467a-9c1e-1b7c3a5d9e02')
    await expect(paperList).not.toContainText('组卷网抓取页面标题')
    await expectNoHorizontalOverflow(page)
    const titleWrap = await paperList.locator('h2', { hasText: '（完整版）' }).first()
      .evaluate((node) => getComputedStyle(node).overflowWrap)
    expect(['anywhere', 'break-word']).toContain(titleWrap)
    // 桌面列头可见，排序按钮在 1280 宽下可点。
    for (const field of ['名称', '入库时间']) {
      const button = page.getByRole('button', { name: new RegExp(`^${field}`) })
      await expect(button).toBeVisible()
      await expect(button).toBeEnabled()
    }
    await page.screenshot({ path: testInfo.outputPath('paper-library.png'), fullPage: true })

    await page.goto('/questions')
    const questionList = await expectListReady(page, '题目列表')
    await expect(questionList).toContainText('已知函数')
    await expectNoHorizontalOverflow(page)
    for (const field of ['名称', '入库时间']) {
      const button = page.getByRole('button', { name: new RegExp(`^${field}`) })
      await expect(button).toBeVisible()
      await expect(button).toBeEnabled()
    }
    await page.screenshot({ path: testInfo.outputPath('question-library.png'), fullPage: true })
    expect(recorded.unexpected).toEqual([])
  })

  test('both libraries keep paging and multi-select usable on a 390x844 narrow screen', async ({ context, page, isMobile }) => {
    test.skip(!isMobile, 'narrow-screen coverage only runs in the mobile project')
    const recorded = await mockLibraries(context)
    await page.setViewportSize({ width: 390, height: 844 })

    await page.goto('/papers')
    await expectListReady(page, '试卷列表')
    await expectNoHorizontalOverflow(page)
    // 小屏在列表顶端也提供同一组排序字段按钮，且可点。
    for (const field of ['名称', '入库时间']) {
      const button = page.getByRole('button', { name: new RegExp(`^${field}`) })
      await expect(button).toBeVisible()
      await expect(button).toBeEnabled()
    }
    const beforeSort = recorded.papers.length
    await page.getByRole('button', { name: /^名称/ }).click()
    await expect.poll(() => recorded.papers[recorded.papers.length - 1].get('sort_by')).toBe('name')
    expect(recorded.papers).toHaveLength(beforeSort + 1)
    await expectNoHorizontalOverflow(page)

    await page.getByRole('button', { name: '批量删除' }).click()
    await page.getByRole('checkbox', { name: '选择试卷 2026年徐汇期末' }).check()
    await expect(page.getByText('已选 1 / 本页 2 张')).toBeVisible()
    await expectNoHorizontalOverflow(page)

    await page.goto('/questions')
    await expectListReady(page, '题目列表')
    await expectNoHorizontalOverflow(page)
    for (const field of ['名称', '入库时间']) {
      const button = page.getByRole('button', { name: new RegExp(`^${field}`) })
      await expect(button).toBeVisible()
      await expect(button).toBeEnabled()
    }
    await page.getByRole('button', { name: '多选' }).click()
    await page.getByRole('checkbox', { name: '选择题目 10231' }).check()
    await expect(page.getByText('已选 1 / 本页 2 道')).toBeVisible()
    await expectNoHorizontalOverflow(page)
    expect(recorded.unexpected).toEqual([])
  })
})
