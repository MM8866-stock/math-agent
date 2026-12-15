// 模块职责：题目详情双入口、费用确认、历史状态、版本刷新与题库批量生成的集成验收测试。
// 验收依据：本轮题目详情生成及批量需求（共享任务 task-10）。
// 只经 MSW 替身观察请求与界面契约，不调用真实模型、生产接口或启停服务。

import { act, screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { QuestionDetail } from '@/features/questions/QuestionDetail'
import { QuestionLibrary } from '@/features/questions/QuestionLibrary'
import type { ProcessingFeatureCardDto, QuestionDto, QuestionMetadataDto, QuestionProcessingDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const HASH = 'a'.repeat(64)

const aiProvenance = {
  answer: { source: 'ai_generated' as const, content_hash: HASH },
  solution: { source: 'ai_generated' as const, content_hash: HASH },
}
const originalProvenance = {
  answer: { source: 'original' as const, content_hash: HASH },
  solution: { source: 'original' as const, content_hash: HASH },
}

const dimension = {
  review_status: 'none', applicability: 'none', current_assessment: null, current_source: null,
  legacy: false, calibration_status: null, stale: false, latest_suggestion: null, latest_decision: null,
}

function metadata(overrides: Partial<QuestionMetadataDto> = {}): QuestionMetadataDto {
  return {
    question_id: 'q-1', version: 3, has_metadata: false, legacy: false,
    dimensions: { knowledge: dimension, difficulty: dimension },
    latest_run: null, assessment_history: [], decision_history: [],
    ...overrides,
  }
}

function card(overrides: Partial<ProcessingFeatureCardDto> = {}): ProcessingFeatureCardDto {
  return {
    completeness: { status: 'analyzable', reasons: [], missing: [], conflicts: [] },
    meaning: {
      objects: ['集合'], representations: ['列举'], variables: [], quantifiers: [],
      conditions: ['A={1,2}'], goal: '求交集', fixed_relations: [], varying_relations: [],
    },
    steps: [
      { id: 'step:1', action: '列举公共元素', depends_on: [], prerequisites: [], evidence_type: 'source', evidence_refs: ['solution'] },
    ],
    turning_points: [],
    knowledge: [{ stable_id: 'hs.set.membership', name: '集合的包含与相等', role: 'core', course_scope: 'hs_required', evidence_refs: ['stem'] }],
    methods: [{ stable_id: 'hs.methods.enumeration', name: '列举法', course_scope: 'hs_required', evidence_refs: ['solution'] }],
    unmapped_concepts: [],
    course_scope: { applicable: ['hs_required'], uncertain: false, explanation: '必修范围' },
    uncertainties: [],
    retrieval_summary: '已知两集合并求交集，用列举法找出公共元素。',
    input_missing_fields: [],
    final_answer: { text: '答案为 A', step_ids: ['step:1'] },
    applied_fields: ['answer_text', 'solution_text'],
    ...overrides,
  }
}

function run(overrides: Partial<NonNullable<QuestionProcessingDto['run']>> = {}) {
  return {
    id: 'run-1',
    status: 'ready' as const,
    input_hash: HASH,
    created_at: '2026-10-23T10:00:00Z',
    started_at: '2026-10-23T10:00:01Z',
    finished_at: '2026-10-23T10:00:05Z',
    attempts: 1,
    error_code: null,
    error_message: null,
    protocol_version: 'question-enrichment-v1',
    catalog_version: 'catalog-v1',
    model: { model_name: 'gpt-test', config_version: 3, process_policy_version: 2 },
    result: card(),
    ...overrides,
  }
}

function processing(overrides: Partial<QuestionProcessingDto> = {}): QuestionProcessingDto {
  return {
    question_id: 'q-1', version: 3, input_hash: HASH, status: 'pending',
    index_status: 'unavailable', index_error: null, settings_url: '/settings/models',
    run: null,
    ...overrides,
  }
}

function question(overrides: Partial<QuestionDto> = {}): QuestionDto {
  return {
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
    ...overrides,
  }
}

function pageOf(items: QuestionDto[], total = items.length, page = 1) {
  return { items, total, page, page_size: 20 }
}

async function waitForListReady() {
  const list = await screen.findByRole('region', { name: '题目列表' })
  await waitFor(() => expect(list).toHaveAttribute('aria-busy', 'false'))
  return list
}

/** 记录请求方法与路径，断言按需读取与不重复读取。 */
function observeRequests() {
  const requests: string[] = []
  const observe = ({ request }: { request: Request }) => {
    requests.push(`${request.method} ${new URL(request.url).pathname}`)
  }
  server.events.on('request:start', observe)
  return { requests, stop: () => server.events.removeListener('request:start', observe) }
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json(question())),
    http.get(`${BASE}/questions/:questionId/papers`, () => HttpResponse.json({ items: [] })),
    http.get(`${BASE}/questions/:questionId/duplicate-candidates`, () => HttpResponse.json({ items: [] })),
    http.get(`${BASE}/questions/:questionId/metadata`, () => HttpResponse.json(metadata())),
    http.get(`${BASE}/questions/:questionId/processing`, () => HttpResponse.json(processing())),
    http.get(`${BASE}/questions/:questionId/solution-sources`, () => HttpResponse.json({ has_zjw_annotated_source: false, items: [] })),
  )
})

describe('题目详情：双入口、确认与历史状态', () => {
  it('双入口默认收起，仅展开 AI 才读取 processing；切到原解析只读来源，来回切换不重复读取', async () => {
    const user = userEvent.setup()
    const { requests, stop } = observeRequests()
    try {
      render(<QuestionDetail questionId="q-1" />)
      await screen.findByRole('heading', { name: '题目详情' })
      await waitFor(() => expect(requests.some((entry) => entry.includes('/metadata'))).toBe(true))

      const original = screen.getByRole('button', { name: '原始答案与解析' })
      const ai = screen.getByRole('button', { name: 'AI 自动生成' })
      expect(original).toHaveAttribute('aria-pressed', 'false')
      expect(ai).toHaveAttribute('aria-pressed', 'false')
      expect(screen.queryByRole('region', { name: 'AI 生成流程' })).toBeNull()
      expect(requests.filter((entry) => entry.includes('/processing'))).toHaveLength(0)
      expect(requests.filter((entry) => entry.includes('/solution-sources'))).toHaveLength(0)

      await user.click(ai)
      expect(await screen.findByText('此题尚未生成 AI 答案。打开页面不会触发模型调用。')).toBeVisible()
      await waitFor(() => expect(requests.filter((entry) => entry.includes('/processing'))).toHaveLength(1))
      expect(requests.filter((entry) => entry.includes('/solution-sources'))).toHaveLength(0)
      expect(ai).toHaveAttribute('aria-pressed', 'true')
      expect(original).toHaveAttribute('aria-pressed', 'false')

      await user.click(original)
      const originalGroup = await screen.findByRole('region', { name: '其他解答' })
      expect(within(originalGroup).getByText('解析正文')).toBeVisible()
      await waitFor(() => expect(requests.filter((entry) => entry.includes('/solution-sources'))).toHaveLength(1))
      expect(requests.filter((entry) => entry.includes('/processing'))).toHaveLength(1)
      expect(ai).toHaveAttribute('aria-pressed', 'false')

      await user.click(ai)
      expect(await screen.findByText('此题尚未生成 AI 答案。打开页面不会触发模型调用。')).toBeVisible()
      expect(requests.filter((entry) => entry.includes('/processing'))).toHaveLength(1)
      expect(requests.filter((entry) => entry.includes('/solution-sources'))).toHaveLength(1)
    } finally {
      stop()
    }
  })

  it('生成前二次确认可能产生的模型费用：返回不发请求，确认后只 POST 一次并携带版本、输入哈希与幂等键', async () => {
    const user = userEvent.setup()
    const posts: Array<Record<string, unknown>> = []
    server.use(http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
      posts.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json(processing({
        status: 'queued',
        run: run({ status: 'queued', result: null }),
      }), { status: 202 })
    }))
    render(<QuestionDetail questionId="q-1" />)
    await user.click(await screen.findByRole('button', { name: 'AI 自动生成' }))
    await screen.findByText('此题尚未生成 AI 答案。打开页面不会触发模型调用。')
    await user.click(screen.getByRole('button', { name: '生成答案、解析、知识点与难度' }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('heading', { name: '确认生成答案、解析、知识点与难度' })).toBeVisible()
    expect(dialog).toHaveTextContent('可能产生模型费用')
    expect(posts).toHaveLength(0)

    await user.click(within(dialog).getByRole('button', { name: '返回' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(posts).toHaveLength(0)

    await user.click(screen.getByRole('button', { name: '生成答案、解析、知识点与难度' }))
    const confirmed = await screen.findByRole('dialog')
    await user.click(within(confirmed).getByRole('button', { name: '确认生成' }))
    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0]).toMatchObject({ version: 3, input_hash: HASH })
    expect(posts[0].idempotency_key).toMatch(/^[0-9a-f-]{36}$/i)
    expect(await screen.findByText('任务已排队，等待后台领取。')).toBeVisible()
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(posts).toHaveLength(1)
  })

  it('输入已变化的历史结果标注过期并默认折叠旧答案，不自动提交', async () => {
    const user = userEvent.setup()
    const posts: string[] = []
    server.use(
      http.get(`${BASE}/questions/q-1/processing`, () => HttpResponse.json(processing({
        status: 'stale',
        run: run({ status: 'stale', input_hash: 'b'.repeat(64), result: card() }),
      }))),
      http.post(`${BASE}/questions/q-1/processing`, () => { posts.push('post'); return HttpResponse.json({}, { status: 500 }) }),
    )
    render(<QuestionDetail questionId="q-1" />)
    await user.click(await screen.findByRole('button', { name: 'AI 自动生成' }))
    expect(await screen.findByText('结果已过期')).toBeVisible()
    expect(screen.getByText(/以下为旧输入的历史结果/)).toBeVisible()
    const history = screen.getByText('查看历史题意与解法').closest('details')
    expect(history).not.toHaveAttribute('open')
    expect(history).toHaveTextContent('列举法')
    expect(screen.queryByRole('region', { name: 'AI 答案' })).toBeNull()
    expect(screen.getByRole('button', { name: '重新生成' })).toBeVisible()
    expect(posts).toHaveLength(0)
  })

  it('生成完成后题目版本增加会刷新题目与教学属性，并重新读取处理状态', async () => {
    const user = userEvent.setup()
    let questionReads = 0
    let metadataReads = 0
    let processingReads = 0
    const refreshed = question({
      version: 4,
      analysis_text: 'AI 生成思路',
      content_provenance: { analysis: { source: 'ai_generated', content_hash: HASH } },
    })
    server.use(
      http.get(`${BASE}/questions/q-1`, () => {
        questionReads += 1
        return HttpResponse.json(questionReads >= 2 ? refreshed : question())
      }),
      http.get(`${BASE}/questions/q-1/metadata`, () => {
        metadataReads += 1
        return HttpResponse.json(metadataReads >= 2 ? metadata({ version: 4, has_metadata: true }) : metadata())
      }),
      http.get(`${BASE}/questions/q-1/processing`, () => {
        processingReads += 1
        if (processingReads === 1) return HttpResponse.json(processing())
        return HttpResponse.json(processing({ version: 4, status: 'ready', run: run({ result: card() }) }))
      }),
      http.post(`${BASE}/questions/q-1/processing`, () => HttpResponse.json(processing({
        status: 'queued',
        run: run({ status: 'queued', result: null }),
      }), { status: 202 })),
    )
    render(<QuestionDetail questionId="q-1" />)
    await user.click(await screen.findByRole('button', { name: 'AI 自动生成' }))
    await screen.findByText('此题尚未生成 AI 答案。打开页面不会触发模型调用。')
    expect(questionReads).toBe(1)
    expect(metadataReads).toBe(1)

    await user.click(screen.getByRole('button', { name: '生成答案、解析、知识点与难度' }))
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '确认生成' }))

    await waitFor(() => expect(questionReads).toBe(2), { timeout: 5000 })
    expect(await screen.findByRole('button', { name: /知识点与难度.*已有记录/ })).toBeVisible()
    expect(metadataReads).toBe(2)
    expect(await screen.findByText('AI 生成思路')).toBeVisible()
    expect(await screen.findByRole('region', { name: 'AI 答案' })).toBeVisible()
    expect(processingReads).toBe(3)
    expect(questionReads).toBe(2)
    expect(metadataReads).toBe(2)
  })
})

describe('题库多选批量 AI 生成', () => {
  it('多选栏一次确认后逐题复用 processing：已有答案跳过，排队任务跟进至完成，期间禁用重复提交', async () => {
    const user = userEvent.setup()
    const posts: Array<{ id: string; body: Record<string, unknown> }> = []
    const reads: string[] = []
    let q1Ready = false
    let listReads = 0
    const q1 = question({ id: 'q-1', question_number: 10231 })
    const q2 = question({ id: 'q-2', question_number: 10232 })
    server.use(
      http.get(`${BASE}/questions`, () => {
        listReads += 1
        // 批量结束后的静默刷新：q-2 已不在页中，只保留仍在页中的 q-1 选择。
        return HttpResponse.json(pageOf(listReads === 1 ? [q1, q2] : [q1]))
      }),
      http.get(`${BASE}/questions/:questionId/processing`, ({ params }) => {
        const id = String(params.questionId)
        reads.push(id)
        if (id === 'q-2') {
          return HttpResponse.json(processing({
            question_id: 'q-2', status: 'ready', run: run({ id: 'run-q-2', result: card() }),
          }))
        }
        if (q1Ready) {
          return HttpResponse.json(processing({
            question_id: 'q-1', status: 'ready', run: run({ id: 'run-q-1', result: card() }),
          }))
        }
        return HttpResponse.json(processing({ question_id: 'q-1' }))
      }),
      http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
        posts.push({ id: 'q-1', body: await request.json() as Record<string, unknown> })
        q1Ready = true
        return HttpResponse.json(processing({
          question_id: 'q-1', status: 'queued', run: run({ id: 'run-q-1', status: 'queued', result: null }),
        }), { status: 202 })
      }),
      http.post(`${BASE}/questions/q-2/processing`, async ({ request }) => {
        posts.push({ id: 'q-2', body: await request.json() as Record<string, unknown> })
        return HttpResponse.json(processing({
          question_id: 'q-2', status: 'queued', run: run({ id: 'run-q-2', status: 'queued', result: null }),
        }), { status: 202 })
      }),
    )
    render(<QuestionLibrary />)
    await waitForListReady()
    await user.click(screen.getByRole('button', { name: '多选' }))
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10232' }))
    expect(screen.getByText('已选 2 / 本页 2 道')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '批量 AI 生成答案与解析' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('本次选择 2 道题目')
    expect(dialog).toHaveTextContent('可能产生模型和索引费用')
    await user.click(within(dialog).getByRole('button', { name: '返回' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(posts).toHaveLength(0)
    expect(reads).toHaveLength(0)

    await user.click(screen.getByRole('button', { name: '批量 AI 生成答案与解析' }))
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '确认批量生成' }))
    const progress = await screen.findByRole('region', { name: '批量 AI 生成进度' })
    expect(await within(progress).findByText('已生成，跳过')).toBeVisible()
    expect(within(progress).getByText('已排队')).toBeVisible()
    expect(within(progress).getByRole('status')).toHaveTextContent('批量 AI 生成 · 已结束 1 / 2 道')
    expect(screen.getByRole('button', { name: '批量 AI 生成答案与解析' })).toBeDisabled()
    expect(screen.queryByRole('dialog')).toBeNull()

    expect(await within(progress).findByText('生成成功', {}, { timeout: 5000 })).toBeVisible()
    expect(within(progress).getByRole('status')).toHaveTextContent('批量 AI 生成 · 已结束 2 / 2 道')
    expect(screen.getByRole('button', { name: '批量 AI 生成答案与解析' })).toBeEnabled()
    const links = within(progress).getAllByRole('link', { name: '查看详情' })
    expect(links.map((link) => link.getAttribute('href'))).toContain('/questions/q-1?solutionView=ai')
    expect(links).toHaveLength(2)
    await user.click(within(progress).getByRole('button', { name: '收起结果' }))
    expect(screen.queryByRole('region', { name: '批量 AI 生成进度' })).toBeNull()

    // 普通列表批量完成后静默刷新一次 GET /questions，并保留仍在页中的选择。
    await waitFor(() => expect(listReads).toBe(2))
    await waitFor(() => expect(screen.getByText('已选 1 / 本页 1 道')).toBeVisible())
    expect(screen.getByRole('checkbox', { name: '选择题目 10231' })).toBeChecked()
    expect(screen.queryByRole('checkbox', { name: '选择题目 10232' })).toBeNull()

    expect(posts.map((entry) => entry.id)).toEqual(['q-1'])
    expect(posts[0].body).toMatchObject({ version: 3, input_hash: HASH })
    expect(posts[0].body.idempotency_key).toMatch(/^[0-9a-f-]{36}$/i)
    expect(reads.filter((id) => id === 'q-2')).toHaveLength(1)
    expect(reads.filter((id) => id === 'q-1')).toHaveLength(2)
  })

  it('批量跟踪中某题 processing 返回 404 时终止该题并给出逐题错误，不再自动重试', async () => {
    const user = userEvent.setup()
    const q1 = question({ id: 'q-1', question_number: 10231 })
    const q2 = question({ id: 'q-2', question_number: 10232 })
    const posts: string[] = []
    let q1Reads = 0
    server.use(
      http.get(`${BASE}/questions`, () => HttpResponse.json(pageOf([q1, q2]))),
      http.get(`${BASE}/questions/:questionId/processing`, ({ params }) => {
        const id = String(params.questionId)
        if (id === 'q-1') {
          q1Reads += 1
          if (q1Reads === 1) return HttpResponse.json(processing({ question_id: 'q-1' }))
          return HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: 'Question not found', request_id: 'missing-question' } }, { status: 404 })
        }
        if (q1Reads === 1) return HttpResponse.json(processing({ question_id: 'q-2' }))
        return HttpResponse.json(processing({
          question_id: 'q-2', status: 'ready', run: run({ id: 'run-q-2', result: card() }),
        }))
      }),
      http.post(`${BASE}/questions/:questionId/processing`, async ({ params }) => {
        const id = String(params.questionId)
        posts.push(id)
        return HttpResponse.json(processing({
          question_id: id, status: 'queued', run: run({ id: `run-${id}`, status: 'queued', result: null }),
        }), { status: 202 })
      }),
    )
    render(<QuestionLibrary />)
    await waitForListReady()
    await user.click(screen.getByRole('button', { name: '多选' }))
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10232' }))
    await user.click(screen.getByRole('button', { name: '批量 AI 生成答案与解析' }))
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '确认批量生成' }))

    expect(await screen.findByText('状态读取失败：请求的数据不存在或已被删除。', {}, { timeout: 5000 })).toBeVisible()
    expect(await screen.findByText('生成成功', {}, { timeout: 5000 })).toBeVisible()
    const progress = screen.getByRole('region', { name: '批量 AI 生成进度' })
    expect(within(progress).getByRole('status')).toHaveTextContent('批量 AI 生成 · 已结束 2 / 2 道')
    expect(within(progress).queryByText(/自动重试/)).toBeNull()
    expect(within(progress).getByRole('button', { name: '收起结果' })).toBeVisible()
    expect(posts).toEqual(['q-1', 'q-2'])

    const readsAfterTermination = q1Reads
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 2200)) })
    expect(q1Reads).toBe(readsAfterTermination)
    expect(within(progress).getByRole('status')).toHaveTextContent('批量 AI 生成 · 已结束 2 / 2 道')
  })

  it('语义检索下批量完成不自动重跑列表查询，仍保留页内选择', async () => {
    const user = userEvent.setup()
    const q1 = question({ id: 'q-1', question_number: 10231 })
    const listQueries: string[] = []
    let q1Ready = false
    server.use(
      http.get(`${BASE}/questions`, ({ request }) => {
        listQueries.push(new URL(request.url).search)
        return HttpResponse.json(pageOf([q1]))
      }),
      http.get(`${BASE}/questions/:questionId/processing`, () => HttpResponse.json(
        q1Ready
          ? processing({ question_id: 'q-1', status: 'ready', run: run({ id: 'run-q-1', result: card() }) })
          : processing({ question_id: 'q-1' }),
      )),
      http.post(`${BASE}/questions/q-1/processing`, () => {
        q1Ready = true
        return HttpResponse.json(processing({
          question_id: 'q-1', status: 'queued', run: run({ id: 'run-q-1', status: 'queued', result: null }),
        }), { status: 202 })
      }),
    )
    render(<QuestionLibrary />)
    await waitForListReady()
    await user.selectOptions(screen.getByLabelText('检索模式'), 'semantic')
    await user.type(screen.getByPlaceholderText(/描述要找的题意或解题方法/), '求交集')
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(listQueries).toHaveLength(2))
    expect(listQueries[1]).toContain('search_mode=semantic')
    await waitForListReady()

    await user.click(screen.getByRole('button', { name: '多选' }))
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.click(screen.getByRole('button', { name: '批量 AI 生成答案与解析' }))
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '确认批量生成' }))
    expect(await screen.findByText('生成成功', {}, { timeout: 5000 })).toBeVisible()
    expect(screen.getByRole('button', { name: '批量 AI 生成答案与解析' })).toBeEnabled()
    // 语义检索会额外调用向量模型：批量结束不得静默重跑列表查询。
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 400)) })
    expect(listQueries).toHaveLength(2)
    expect(screen.getByText('已选 1 / 本页 1 道')).toBeVisible()
  })

  it('所选题目已有 AI 答案与解析时禁用批量生成', async () => {
    const user = userEvent.setup()
    const q1 = question({ id: 'q-1', question_number: 10231, content_provenance: aiProvenance })
    server.use(http.get(`${BASE}/questions`, () => HttpResponse.json(pageOf([q1]))))
    render(<QuestionLibrary />)
    await waitForListReady()
    await user.click(screen.getByRole('button', { name: '多选' }))
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    expect(screen.getByRole('button', { name: '批量 AI 生成答案与解析' })).toBeDisabled()
    expect(screen.getByText('所选题目已有 AI 答案与解析，无需重复生成')).toBeVisible()
  })

  it('批量 AI 生成只提交缺少 AI 答案或解析的题目，原始来源不算', async () => {
    const user = userEvent.setup()
    const q1 = question({ id: 'q-1', question_number: 10231, content_provenance: aiProvenance })
    const q2 = question({ id: 'q-2', question_number: 10232, content_provenance: originalProvenance })
    const reads: string[] = []
    const posts: string[] = []
    let q2Ready = false
    server.use(
      http.get(`${BASE}/questions`, () => HttpResponse.json(pageOf([q1, q2]))),
      http.get(`${BASE}/questions/:questionId/processing`, ({ params }) => {
        const id = String(params.questionId)
        reads.push(id)
        return HttpResponse.json(q2Ready
          ? processing({ question_id: 'q-2', status: 'ready', run: run({ id: 'run-q-2', result: card() }) })
          : processing({ question_id: 'q-2' }))
      }),
      http.post(`${BASE}/questions/q-2/processing`, () => {
        posts.push('q-2')
        q2Ready = true
        return HttpResponse.json(processing({
          question_id: 'q-2', status: 'queued', run: run({ id: 'run-q-2', status: 'queued', result: null }),
        }), { status: 202 })
      }),
    )
    render(<QuestionLibrary />)
    await waitForListReady()
    await user.click(screen.getByRole('button', { name: '多选' }))
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10232' }))
    await user.click(screen.getByRole('button', { name: '批量 AI 生成答案与解析' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('本次选择 2 道题目，其中 1 道缺少 AI 答案或解析，将只提交这些题目')
    expect(dialog).toHaveTextContent('已跳过 1 道已有 AI 答案与解析的题目')
    await user.click(within(dialog).getByRole('button', { name: '确认批量生成' }))
    const progress = await screen.findByRole('region', { name: '批量 AI 生成进度' })
    expect(await within(progress).findByText('生成成功', {}, { timeout: 5000 })).toBeVisible()
    expect(posts).toEqual(['q-2'])
    expect(reads).not.toContain('q-1')
    expect(within(progress).getAllByRole('link', { name: '查看详情' })).toHaveLength(1)
  })
})
