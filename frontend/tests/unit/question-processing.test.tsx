// 模块职责：初加工面板与题库筛选/语义检索的前端验收测试。
// 验收依据：docs/delivery/specs/2026-10-23-题库后台初加工第一版.md 验收条件 5、6。
// 只覆盖界面契约与请求行为，不发起真实后端调用（全部经 MSW 替身）。

import { screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { QuestionLibrary } from '@/features/questions/QuestionLibrary'
import { QuestionProcessingPanel } from '@/features/questions/QuestionProcessingPanel'
import type { ProcessingFeatureCardDto, ProcessingSolutionCardDto, QuestionDto, QuestionProcessingDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const HASH = 'a'.repeat(64)

const card: ProcessingFeatureCardDto = {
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
    result: card,
    ...overrides,
  }
}

function processing(overrides: Partial<QuestionProcessingDto> = {}): QuestionProcessingDto {
  return {
    question_id: 'q-1',
    version: 1,
    input_hash: HASH,
    status: 'pending',
    index_status: 'unavailable',
    index_error: null,
    settings_url: '/settings/models',
    run: null,
    ...overrides,
  }
}

function question(overrides: Partial<QuestionDto> = {}): QuestionDto {
  return {
    id: 'q-1',
    question_number: 1,
    question_type: 'choice',
    stem_text: '已知两集合，求交集。',
    quality_status: 'active',
    subject: 'math',
    stage: 'high',
    grade: '10',
    difficulty_score: 0.3,
    difficulty_label: '基础',
    paper_count: 0,
    version: 1,
    created_at: '2026-03-01T00:00:00Z',
    updated_at: '2026-03-01T00:00:00Z',
    processing_status: 'pending',
    ...overrides,
  }
}

/** 装配初加工 GET 替身，返回给定状态。 */
function serveProcessing(payload: QuestionProcessingDto) {
  server.use(http.get(`${BASE}/questions/q-1/processing`, () => HttpResponse.json(payload)))
}

describe('QuestionProcessingPanel', () => {
  it('步骤隐藏内部推导，旧版解答默认折叠', async () => {
    const result = { ...card,
      turning_points: [{ step_id: 'step:1', description: '关键是仅保留共同元素', evidence_refs: ['solution'] }],
    }
    serveProcessing(processing({ status: 'ready', run: run({ result }) }))
    const first = render(<QuestionProcessingPanel question={question()} />)
    expect(await screen.findByRole('list', { name: '解题步骤' })).toHaveTextContent('列举公共元素')
    expect(screen.queryByText('关键是仅保留共同元素')).toBeNull()
    first.unmount()
    serveProcessing(processing({ status: 'stale', run: run({ status: 'stale', result }) }))
    render(<QuestionProcessingPanel question={question()} />)
    await screen.findByText('结果已过期')
    const history = screen.getByText('查看旧版 AI 解答').closest('details')
    expect(history).not.toHaveAttribute('open')
    expect(history?.querySelector('summary')).not.toHaveTextContent('列举公共元素')
    expect(history).toHaveTextContent('列举公共元素')
  })

  it('打开详情只读状态，不自动创建付费任务', async () => {
    const posts: unknown[] = []
    serveProcessing(processing())
    server.use(http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
      posts.push(await request.json())
      return HttpResponse.json(processing({ status: 'queued' }), { status: 202 })
    }))

    render(<QuestionProcessingPanel question={question()} />)

    expect(await screen.findByText(/暂无 AI 解答/)).toBeInTheDocument()
    expect(screen.queryByText(/打开页面不会触发模型调用/)).toBeNull()
    // 未点击前不得提交任何请求。
    expect(posts).toHaveLength(0)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '生成答案与解析' })).toBeEnabled()
  })

  it('显式确认后才提交一次带版本与幂等键的生成请求，返回确认框不发请求', async () => {
    const user = userEvent.setup()
    const posts: Array<Record<string, unknown>> = []
    serveProcessing(processing())
    server.use(http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
      posts.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json(processing({ status: 'queued', run: run({ status: 'queued', result: null }) }), { status: 202 })
    }))

    render(<QuestionProcessingPanel question={question()} />)
    await screen.findByText(/暂无 AI 解答/)

    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    let dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('可能产生模型费用')
    expect(posts).toHaveLength(0)

    await user.click(within(dialog).getByRole('button', { name: '返回' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(posts).toHaveLength(0)

    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].version).toBe(1)
    expect(posts[0].input_hash).toBe(HASH)
    expect(String(posts[0].idempotency_key)).toHaveLength(36)
    expect(await screen.findByText(/任务已排队，等待后台领取/)).toBeInTheDocument()
  })

  it('失败时显示可行动原因，绝不展示成功状态', async () => {
    const user = userEvent.setup()
    serveProcessing(processing())
    server.use(http.post(`${BASE}/questions/q-1/processing`, () => HttpResponse.json(
      { error: { code: 'CONFIG_UNAVAILABLE', message: '用途尚未配置', request_id: 'r', trace_id: 'r' } },
      { status: 503 },
    )))

    render(<QuestionProcessingPanel question={question()} />)
    await screen.findByText(/暂无 AI 解答/)
    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    await user.click(await screen.findByRole('button', { name: '确认生成' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('模型配置暂时不可用')
    expect(screen.queryByText('已就绪')).not.toBeInTheDocument()
  })

  it('派发待补时提示无需重复点击', async () => {
    const user = userEvent.setup()
    serveProcessing(processing())
    server.use(http.post(`${BASE}/questions/q-1/processing`, () => HttpResponse.json(
      processing({ status: 'queued', run: run({ status: 'queued', result: null }), dispatch_pending: true }),
      { status: 202 },
    )))

    render(<QuestionProcessingPanel question={question()} />)
    await screen.findByText(/暂无 AI 解答/)
    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    await user.click(await screen.findByRole('button', { name: '确认生成' }))

    expect(await screen.findByText(/后台会自动补投；无需重复点击/)).toBeInTheDocument()
  })

  it('过期结果标注为历史并提示重新分析', async () => {
    serveProcessing(processing({ status: 'stale', run: run({ status: 'stale' }) }))

    render(<QuestionProcessingPanel question={question()} />)

    expect(await screen.findByText(/以下为旧输入的历史结果/)).toBeInTheDocument()
    expect(screen.getByText('结果已过期')).toBeInTheDocument()
  })

  it('有疑点时保留提示和步骤', async () => {
    serveProcessing(processing({ status: 'needs_review', run: run({ status: 'needs_review' }) }))

    render(<QuestionProcessingPanel question={question()} />)

    expect(await screen.findByText(/存在疑点/)).toBeInTheDocument()
    expect(screen.getByText('列举公共元素')).toBeInTheDocument()
  })

  it('解答不展示后台索引状态', async () => {
    serveProcessing(processing({
      status: 'ready',
      run: run(),
      index_status: 'unavailable',
      index_error: '当前独立检索向量模型不可用，请检查模型服务中心配置',
    }))

    render(<QuestionProcessingPanel question={question()} />)

    await screen.findByText('列举公共元素')
    expect(screen.queryByText(/当前独立检索向量模型不可用/)).toBeNull()
    expect(screen.queryByText(/派生语义索引：不可用/)).toBeNull()
  })

  it('解答不展示后台模型和协议版本', async () => {
    serveProcessing(processing({ status: 'ready', run: run() }))

    render(<QuestionProcessingPanel question={question()} />)

    await screen.findByText('列举公共元素')
    expect(screen.queryByText(/gpt-test/)).toBeNull()
    expect(screen.queryByText(/配置版本/)).not.toBeInTheDocument()
    expect(screen.queryByText(/流程版本 2/)).toBeNull()
    expect(screen.queryByText(/目录 catalog-v1/)).toBeNull()
  })

  it('生成完成且题目版本未变时仍刷新题目元数据', async () => {
    const changed = vi.fn(async () => {})
    serveProcessing(processing({ status: 'running', run: run({ status: 'running', result: null }) }))
    render(<QuestionProcessingPanel question={question()} onQuestionChanged={changed} />)
    expect(await screen.findByText(/正在生成答案与解析，状态将自动刷新/)).toBeInTheDocument()
    expect(changed).not.toHaveBeenCalled()

    serveProcessing(processing({ status: 'ready', run: run() }))
    await userEvent.click(screen.getByRole('button', { name: '刷新状态' }))
    expect(await screen.findByText('列举公共元素')).toBeInTheDocument()
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(1))
  })

  it('题目版本变化后丢弃旧会话与旧卡片', async () => {
    serveProcessing(processing({ status: 'ready', run: run() }))

    const { rerender } = render(<QuestionProcessingPanel question={question()} />)
    expect(await screen.findByText('列举公共元素')).toBeInTheDocument()

    rerender(<QuestionProcessingPanel question={question({ version: 2 })} />)

    expect(await screen.findByText(/题目已被其他操作更新/)).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText('列举公共元素')).not.toBeInTheDocument())
  })

  it('解答请求固定携带 solution 模式，未勾选中等思考时不发送思考等级', async () => {
    const user = userEvent.setup()
    const posts: Array<Record<string, unknown>> = []
    serveProcessing(processing())
    server.use(http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
      posts.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json(processing({ status: 'queued', run: run({ status: 'queued', result: null }) }), { status: 202 })
    }))

    render(<QuestionProcessingPanel question={question()} />)
    await screen.findByText(/暂无 AI 解答/)
    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('heading', { name: '确认生成答案与解析' })).toBeVisible()
    expect(dialog).toHaveTextContent('自动保存为 AI 解答')
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0]).toMatchObject({ version: 1, input_hash: HASH, mode: 'solution', preview: false })
    expect(posts[0]).not.toHaveProperty('solution_thinking_level')
  })

  it('勾选中等思考后额外发送 solution_thinking_level', async () => {
    const user = userEvent.setup()
    const posts: Array<Record<string, unknown>> = []
    serveProcessing(processing())
    server.use(http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
      posts.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json(processing({ status: 'queued', run: run({ status: 'queued', result: null }) }), { status: 202 })
    }))

    render(<QuestionProcessingPanel question={question()} />)
    await screen.findByText(/暂无 AI 解答/)
    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('checkbox', { name: /本次使用中等思考/ }))
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0]).toMatchObject({ mode: 'solution', solution_thinking_level: 'medium' })
  })

  it('解答模式结果只呈现解题内容，不伪造知识点与难度', async () => {
    const solution: ProcessingSolutionCardDto = {
      completeness: { status: 'analyzable', reasons: [], missing: [], conflicts: [] },
      meaning: card.meaning,
      steps: card.steps,
      turning_points: [],
      uncertainties: [],
      retrieval_summary: '已知两集合并求交集。',
      input_missing_fields: [],
      final_answer: { text: 'A={2}', step_ids: ['step:1'] },
      applied_fields: ['answer_text'],
    }
    serveProcessing(processing({ status: 'ready', run: run({ mode: 'solution', result: solution }) }))

    render(<QuestionProcessingPanel question={question()} />)

    expect(await screen.findByRole('region', { name: 'AI 解答' })).toHaveTextContent('A={2}')
    expect(screen.queryByText('由第 1 步得出')).toBeNull()
    expect(screen.getByText('参考答案')).toBeInTheDocument()
    expect(screen.queryByText('知识点、方法与依据')).not.toBeInTheDocument()
    expect(screen.queryByText(/课程适用范围/)).not.toBeInTheDocument()
  })

  it('旧版解答结果缺少最终答案时明确说明，不伪造答案', async () => {
    const solution: ProcessingSolutionCardDto = {
      completeness: { status: 'analyzable', reasons: [], missing: [], conflicts: [] },
      meaning: card.meaning,
      steps: card.steps,
      turning_points: [],
      uncertainties: [],
      retrieval_summary: '已知两集合并求交集。',
      input_missing_fields: [],
    }
    serveProcessing(processing({ status: 'ready', run: run({ mode: 'solution', result: solution }) }))

    render(<QuestionProcessingPanel question={question()} />)

    expect(await screen.findByText('旧版结果未记录最终答案，可重新生成答案与解析。')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '参考答案' })).not.toBeInTheDocument()
    expect(screen.queryByText('知识点、方法与依据')).not.toBeInTheDocument()
  })

  it('旧卡片只展示解题内容', async () => {
    serveProcessing(processing({ status: 'ready', run: run() }))

    render(<QuestionProcessingPanel question={question()} />)

    await screen.findByText('列举公共元素')
    expect(screen.queryByText('完整生成')).toBeNull()
    expect(screen.queryByText('知识点、方法与依据')).toBeNull()
    expect(screen.queryByText(/集合的包含与相等/)).toBeNull()
  })

  it('解答隐藏超时与思考等级', async () => {
    serveProcessing(processing({
      status: 'ready',
      run: run({ mode: 'solution', model: { model_name: 'gpt-test', config_version: 3, process_policy_version: 2, timeout_seconds: 180, thinking_level: 'medium' } }),
    }))
    const first = render(<QuestionProcessingPanel question={question()} />)

    await screen.findByText('列举公共元素')
    expect(screen.queryByText(/超时 180 秒/)).toBeNull()
    expect(screen.queryByText(/思考等级 medium/)).toBeNull()
    first.unmount()

    serveProcessing(processing({ status: 'ready', run: run() }))
    render(<QuestionProcessingPanel question={question()} />)

    await screen.findByText('列举公共元素')
    expect(screen.queryByText(/gpt-test/)).toBeNull()
    expect(screen.queryByText(/超时 \d+ 秒/)).not.toBeInTheDocument()
    expect(screen.queryByText(/思考等级/)).not.toBeInTheDocument()
  })

  it('难度与知识点分析进行中时禁用解答按钮并说明原因', async () => {
    serveProcessing(processing())

    render(<QuestionProcessingPanel question={question()} metadataActive />)

    expect(await screen.findByText(/暂无 AI 解答/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '生成答案与解析' })).toBeDisabled()
    expect(screen.getByText('难度与知识点分析中，请等待任务结束后再生成解答。')).toBeInTheDocument()
    expect(screen.queryByText('保留原文和人工编辑，不生成难度与知识点。')).not.toBeInTheDocument()
  })

  it('失败重试沿用同一幂等键，改变中等思考选择后换新键', async () => {
    const user = userEvent.setup()
    const posts: Array<Record<string, unknown>> = []
    serveProcessing(processing())
    server.use(http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
      posts.push(await request.json() as Record<string, unknown>)
      if (posts.length <= 2) {
        return HttpResponse.json(
          { error: { code: 'CONFIG_UNAVAILABLE', message: '用途尚未配置', request_id: 'r', trace_id: 'r' } },
          { status: 503 },
        )
      }
      return HttpResponse.json(processing({ status: 'queued', run: run({ status: 'queued', result: null }) }), { status: 202 })
    }))

    render(<QuestionProcessingPanel question={question()} />)
    await screen.findByText(/暂无 AI 解答/)
    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    let dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))
    await waitFor(() => expect(posts).toHaveLength(1))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('模型配置暂时不可用')

    // 同一输入、同一思考选择重试：沿用幂等键，不重复计费。
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))
    await waitFor(() => expect(posts).toHaveLength(2))
    expect(posts[1].idempotency_key).toBe(posts[0].idempotency_key)
    expect(posts[1]).not.toHaveProperty('solution_thinking_level')

    // 改变思考选择后换新键，避免复用旧请求。
    dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('checkbox', { name: /本次使用中等思考/ }))
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))
    await waitFor(() => expect(posts).toHaveLength(3))
    expect(posts[2].idempotency_key).not.toBe(posts[0].idempotency_key)
    expect(posts[2]).toMatchObject({ mode: 'solution', solution_thinking_level: 'medium' })
  })

  it('排队与生成期间通过 onActiveChange 报告占用，结束后释放', async () => {
    const active = vi.fn()
    serveProcessing(processing({ status: 'running', run: run({ status: 'running', result: null }) }))
    render(<QuestionProcessingPanel question={question()} onActiveChange={active} />)
    expect(await screen.findByText(/正在生成答案与解析，状态将自动刷新/)).toBeInTheDocument()
    await waitFor(() => expect(active).toHaveBeenLastCalledWith(true))

    serveProcessing(processing({ status: 'ready', run: run() }))
    await userEvent.click(screen.getByRole('button', { name: '刷新状态' }))
    await waitFor(() => expect(active).toHaveBeenLastCalledWith(false))
  })

  it('新解答卡展示思路点睛、解题步骤、验算、易错点且无二次复核', async () => {
    const solution: ProcessingSolutionCardDto = {
      completeness: { status: 'analyzable', reasons: [], missing: [], conflicts: [] },
      meaning: card.meaning,
      entry: '抓住两集合公共元素这一核心条件',
      steps: card.steps,
      turning_points: [],
      verification: '回代集合 A、B 验证元素 2 同时属于两集合',
      pitfall: '容易漏掉空集或重复计数',
      uncertainties: [],
      retrieval_summary: '已知两集合并求交集。',
      input_missing_fields: [],
      final_answer: { text: 'A∩B={2}', step_ids: ['step:1'] },
    }
    serveProcessing(processing({ status: 'ready', run: run({ mode: 'solution', result: solution }) }))

    render(<QuestionProcessingPanel question={question()} />)

    expect(await screen.findByRole('region', { name: '思路点睛' })).toHaveTextContent('抓住两集合公共元素这一核心条件')
    expect(screen.getByRole('list', { name: '解题步骤' })).toHaveTextContent('列举公共元素')
    expect(screen.getByRole('region', { name: '验算' })).toHaveTextContent('回代集合 A、B 验证元素 2 同时属于两集合')
    expect(screen.getByRole('region', { name: '易错点' })).toHaveTextContent('容易漏掉空集或重复计数')
    expect(screen.queryByText(/二次复核/)).not.toBeInTheDocument()
  })

  it('新解答卡 entry/verification/pitfall 可选，entry 与步骤重复时隐藏思路点睛', async () => {
    const solution: ProcessingSolutionCardDto = {
      completeness: { status: 'analyzable', reasons: [], missing: [], conflicts: [] },
      meaning: card.meaning,
      entry: '列举公共元素',
      steps: card.steps,
      turning_points: [],
      verification: null,
      pitfall: '',
      uncertainties: [],
      retrieval_summary: '已知两集合并求交集。',
      input_missing_fields: [],
      final_answer: { text: 'A∩B={2}', step_ids: ['step:1'] },
    }
    serveProcessing(processing({ status: 'ready', run: run({ mode: 'solution', result: solution }) }))

    render(<QuestionProcessingPanel question={question()} />)

    expect(await screen.findByRole('list', { name: '解题步骤' })).toHaveTextContent('列举公共元素')
    expect(screen.queryByRole('region', { name: '思路点睛' })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '验算' })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '易错点' })).not.toBeInTheDocument()
    expect(screen.queryByText(/二次复核/)).not.toBeInTheDocument()
  })
})

describe('QuestionLibrary 初加工筛选与语义检索', () => {
  function listPayload(items: QuestionDto[]) {
    return { items, total: items.length, page: 1, page_size: 20 }
  }

  it('默认关键词检索并在标题处说明两种模式差异', async () => {
    const queries: string[] = []
    server.use(http.get(`${BASE}/questions`, ({ request }) => {
      queries.push(new URL(request.url).search)
      return HttpResponse.json(listPayload([question()]))
    }))

    render(<QuestionLibrary />)

    expect(await screen.findByText(/关键词检索/)).toBeInTheDocument()
    expect(screen.getByLabelText('检索模式')).toHaveValue('keyword')
    expect(screen.getByRole('option', { name: '语义（独立向量）' })).toBeInTheDocument()
    expect(queries[0]).not.toContain('search_mode=semantic')
  })

  it('把初加工状态与检索模式作为已应用条件发送，语义模式禁用字段排序', async () => {
    const user = userEvent.setup()
    const queries: string[] = []
    server.use(http.get(`${BASE}/questions`, ({ request }) => {
      queries.push(new URL(request.url).search)
      return HttpResponse.json(listPayload([question({ processing_status: 'ready' })]))
    }))

    render(<QuestionLibrary />)
    await screen.findByText('初加工：AI 生成')

    await user.selectOptions(screen.getByLabelText('初加工状态'), 'ready')
    await user.selectOptions(screen.getByLabelText('检索模式'), 'semantic')
    await user.type(screen.getByPlaceholderText(/描述要找的题意或解题方法/), '求交集')
    await user.click(screen.getByRole('button', { name: '搜索' }))

    await waitFor(() => expect(queries.some((query) => query.includes('processing_status=ready'))).toBe(true))
    const applied = queries[queries.length - 1]
    expect(applied).toContain('search_mode=semantic')
    expect(applied).toContain('processing_status=ready')
    expect(decodeURIComponent(applied)).toContain('q=求交集')
    expect(await screen.findByText(/语义检索（按相似度排序）/)).toBeInTheDocument()
    // 语义检索始终按相似度排序，字段排序必须禁用。
    expect(screen.getByRole('button', { name: '题干排序' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '最新' })).toBeDisabled()
  })

  it.each([
    {
      code: 'QUESTION_RETRIEVAL_INDEX_UNAVAILABLE',
      upstream: '当前检索模型空间没有可用索引 upstream 401 sk-live-secret-index',
      expected: /当前独立检索空间没有可用索引/,
      actionable: /显式分析题目/,
    },
    {
      code: 'QUESTION_RETRIEVAL_MODEL_UNAVAILABLE',
      upstream: 'http://internal-llm.invalid:9999/v1/embeddings 401 invalid api key',
      expected: /尚未启用可用的独立检索向量模型/,
      actionable: /模型服务中心/,
    },
    {
      code: 'QUESTION_RETRIEVAL_QUERY_FAILED',
      upstream: 'upstream 502 gateway error sk-live-secret-query',
      expected: /独立语义查询暂不可用/,
      actionable: /检查检索模型连接/,
    },
  ])('语义检索不可用 $code 时展示固定可操作中文，不回显上游原文、不静默回退关键词', async ({ code, upstream, expected, actionable }) => {
    const user = userEvent.setup()
    const queries: string[] = []
    server.use(http.get(`${BASE}/questions`, ({ request }) => {
      queries.push(new URL(request.url).search)
      return HttpResponse.json(
        { error: { code, message: upstream, request_id: 'r', trace_id: 'r' } },
        { status: 503 },
      )
    }))

    render(<QuestionLibrary />)
    // Initial request also returns 503; wait for it to settle before changing a disabled filter.
    await screen.findByRole('alert')
    await waitFor(() => expect(screen.getByRole('button', { name: '搜索' })).toBeEnabled())

    await user.selectOptions(screen.getByLabelText('检索模式'), 'semantic')
    await user.type(screen.getByPlaceholderText(/描述要找的题意或解题方法/), '求交集')
    const sentBeforeSearch = queries.length
    await user.click(screen.getByRole('button', { name: '搜索' }))

    await waitFor(() => expect(queries.length).toBeGreaterThan(sentBeforeSearch))
    const alert = await screen.findByRole('alert')
    // 专用码展示安全固定中文与可操作指引，不回显上游 message 原文。
    expect(alert).toHaveTextContent(expected)
    expect(alert).toHaveTextContent(actionable)
    expect(alert).toHaveTextContent(/不会回退为关键词检索/)
    expect(alert).not.toHaveTextContent('提交的内容不符合要求')
    expect(alert.textContent).not.toContain('sk-live-secret')
    expect(alert.textContent).not.toContain('internal-llm.invalid')
    expect(alert.textContent).not.toContain('upstream 502')
    // 明确失败：不得伪装成"没有符合条件的题目"，也不得静默改发关键词检索。
    expect(screen.queryByText('没有符合条件的题目')).not.toBeInTheDocument()
    // 搜索后不得静默改发关键词检索（初始加载请求不计入）。
    const searchQueries = queries.slice(sentBeforeSearch)
    expect(searchQueries.length).toBeGreaterThan(0)
    expect(searchQueries.every((query) => query.includes('search_mode=semantic'))).toBe(true)
  })

  it('列表行展示初加工状态标签', async () => {
    server.use(http.get(`${BASE}/questions`, () =>
      HttpResponse.json(listPayload([question({ processing_status: 'needs_review' })]))))

    render(<QuestionLibrary />)

    expect(await screen.findByText('初加工：AI 生成 · 有疑点')).toBeInTheDocument()
  })
})
