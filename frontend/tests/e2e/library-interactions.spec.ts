// 模块职责：前端自动化测试（frontend/tests/e2e/library-interactions.spec.ts）。

import { expect, test, type BrowserContext } from '@playwright/test'

import type { PaperDto, QuestionDto, QuestionPaperDto } from '../../src/lib/api/types'

const sharedStem = '来源试卷中的共享题目：求集合的交集。'
const paper: PaperDto = {
  id: 'paper-source', paper_title: '来源试卷', source_provider: 'zjw',
  subject: 'math', stage: 'high_school', grade: 'grade_10', semester: null,
  exam_year: 2026, region: '徐汇', exam_type: '期末', source_citation: '来源试卷',
  question_count: 1, current_result_job_id: null, version: 1,
  created_at: '2026-07-12T00:00:00Z', updated_at: '2026-07-12T00:00:00Z',
}
const source: QuestionPaperDto = {
  paper_id: paper.id, paper_title: paper.paper_title, source_order: 1, question_no: '12',
  source_citation: '来源试卷', exam_year: 2026, region: '徐汇', exam_type: '期末',
}

async function mockLibraries(context: BrowserContext) {
  let questions: QuestionDto[] = Array.from({ length: 21 }, (_, index) => ({
    id: `q-${index + 1}`, question_number: 10231 + index, question_type: 'choice',
    stem_text: index === 0 ? sharedStem : `第 ${index + 1} 道题：求 $x^2+1$ 的值。${'已知函数满足题设条件，请求出取值范围。'.repeat(8)}`,
    quality_status: index % 2 ? 'provisional' : 'active',
    subject: 'math', stage: 'high_school', grade: 'grade_10',
    difficulty_score: null, difficulty_label: null, paper_count: 2, version: 1,
    created_at: '2026-07-12T00:00:00Z', updated_at: '2026-07-12T00:00:00Z',
    options_json: { A: '1', B: '2' }, answer_text: 'A', solution_text: '完整解析',
    formulas: null, figures: null, content_fingerprint: 'a'.repeat(64), knowledge_points: [],
  }))
  const deletedIds: string[] = []
  const unexpectedRequests: string[] = []

  // 全部 API 都拦截，包括未知路径；浏览器测试不得对真实题库发起写操作。
  await context.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace('/api/v1', '')
    const method = request.method()
    if (method === 'GET' && path === '/questions') {
      const page = Number(url.searchParams.get('page') || '1')
      await route.fulfill({ json: {
        items: questions.slice((page - 1) * 20, page * 20), total: questions.length, page, page_size: 20,
      } })
      return
    }
    if (method === 'GET' && path === '/papers') {
      await route.fulfill({ json: { items: [paper], total: 1, page: 1, page_size: 20 } })
      return
    }
    if (method === 'GET' && path === `/papers/${paper.id}`) {
      await route.fulfill({ json: paper })
      return
    }
    if (method === 'GET' && path === `/papers/${paper.id}/questions`) {
      await route.fulfill({ json: { items: [{
        question_id: 'q-1', question_number: 10231, source_order: 1, question_no: '12',
        question_type: 'choice', stem_text: sharedStem, quality_status: 'active',
        candidate_id: null, candidate_status: null, duplicate_of_question_id: null,
      }] } })
      return
    }
    if (method === 'GET' && /\/papers\/(?:processing-history|audit-events)$/.test(path.replace(`/papers/${paper.id}`, '/papers'))) {
      await route.fulfill({ json: { items: [] } })
      return
    }
    if (method === 'GET' && /^\/questions\/[^/]+\/papers$/.test(path)) {
      await route.fulfill({ json: { items: [
        { ...source, paper_id: 'paper-other', paper_title: '另一张引用试卷' }, source,
      ] } })
      return
    }
    if (method === 'GET' && /^\/questions\/[^/]+\/duplicate-candidates$/.test(path)) {
      await route.fulfill({ json: { items: [] } })
      return
    }
    const questionMatch = path.match(/^\/questions\/([^/]+)$/)
    if (questionMatch && method === 'GET') {
      await route.fulfill({ json: questions.find((question) => question.id === questionMatch[1]) })
      return
    }
    if (questionMatch && method === 'DELETE') {
      deletedIds.push(questionMatch[1])
      questions = questions.filter((question) => question.id !== questionMatch[1])
      await route.fulfill({ json: { detached_papers: 2, paper_ids: ['paper-other', paper.id] } })
      return
    }
    unexpectedRequests.push(`${method} ${path}`)
    await route.fulfill({ status: 501, json: { error: { code: 'MOCK_NOT_CONFIGURED', message: 'Unexpected test API' } } })
  })
  return { deletedIds, unexpectedRequests }
}

test('question cards keep compact responsive layout and safe page-scoped multi-selection', async ({ context, page, isMobile }, testInfo) => {
  const state = await mockLibraries(context)
  await page.goto('/questions')
  const list = page.getByRole('region', { name: '题目列表' })
  const cards = list.getByRole('article')
  await expect(cards).toHaveCount(20)
  await expect(list).toHaveCSS('display', 'grid')

  const boxes = await cards.evaluateAll((elements) => elements.slice(0, 4).map((element) => {
    const { x, y, width, height } = element.getBoundingClientRect()
    return { x, y, width, height }
  }))
  expect(boxes.every((box) => box.width > 0 && box.height < 300)).toBe(true)
  if (isMobile) {
    expect(boxes[1].x).toBeCloseTo(boxes[0].x)
    expect(boxes[1].y).toBeGreaterThan(boxes[0].y)
  } else {
    expect(boxes[2].y).toBeCloseTo(boxes[0].y)
    expect(boxes[2].x).toBeGreaterThan(boxes[0].x)
    expect(boxes[3].y).toBeGreaterThan(boxes[0].y)
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.screenshot({ path: testInfo.outputPath('question-cards.png') })

  await page.getByRole('button', { name: '多选', exact: true }).click()
  await page.getByRole('checkbox', { name: '选择题目 10231', exact: true }).check()
  await page.getByRole('checkbox', { name: '选择题目 10232', exact: true }).check()
  await expect(page).toHaveURL(/\/questions$/)
  await expect(page.getByText('已选 2 / 本页 20 道')).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('question-multi-select.png') })
  await page.getByRole('button', { name: '下一页' }).click()
  await expect(page.getByText('已选 0 / 本页 1 道')).toBeVisible()
  await expect(page.getByRole('checkbox', { name: '选择题目 10251', exact: true })).not.toBeChecked()
  await page.getByRole('button', { name: '上一页' }).click()
  await expect(page.getByText('已选 0 / 本页 20 道')).toBeVisible()
  await page.getByRole('checkbox', { name: '选择题目 10231', exact: true }).check()
  await page.getByRole('checkbox', { name: '选择题目 10232', exact: true }).check()
  await page.getByRole('button', { name: '删除所选（2）' }).click()
  await expect(page.getByRole('dialog', { name: '删除所选题目？' })).toBeVisible()
  expect(state.deletedIds).toEqual([])
  await page.getByRole('button', { name: '确认删除', exact: true }).click()
  await expect(page.getByRole('status', { name: '删除结果' })).toContainText('已删除 2 道题目')
  await expect(list.getByRole('checkbox')).toHaveCount(19)
  expect(state.deletedIds).toEqual(['q-1', 'q-2'])
  expect(state.unexpectedRequests).toEqual([])
})

test('question returns to its source paper after refresh and opening the URL in a new tab', async ({ context, page }) => {
  const state = await mockLibraries(context)
  await page.goto('/papers')
  await page.getByRole('link', { name: /来源试卷/ }).click()
  await expect(page).toHaveURL(/\/papers\/paper-source$/)
  await page.getByRole('link', { name: sharedStem }).click()
  await expect(page).toHaveURL(/\/questions\/q-1\?fromPaper=paper-source$/)
  const detailUrl = page.url()
  await page.reload()
  const back = page.getByRole('link', { name: /返回试卷：来源试卷/ })
  await expect(back).toHaveAttribute('href', '/papers/paper-source')
  await back.click()
  await expect(page).toHaveURL(/\/papers\/paper-source$/)
  await expect(page.getByRole('heading', { name: '来源试卷', exact: true })).toBeVisible()

  const direct = await context.newPage()
  await direct.goto(detailUrl)
  await expect(direct.getByRole('link', { name: /返回试卷：来源试卷/ })).toHaveAttribute('href', '/papers/paper-source')
  await direct.goto('/questions/q-1')
  await expect(direct.getByRole('link', { name: /返回题目库/ })).toHaveAttribute('href', '/questions')
  expect(state.deletedIds).toEqual([])
  expect(state.unexpectedRequests).toEqual([])
})
