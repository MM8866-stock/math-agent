// 模块职责：解答预览生成、轮询、重开可见、保存/不保存决策与防串题的前端单元测试。
// 只覆盖界面契约与请求行为，不发起真实后端调用（全部经 MSW 替身）。

import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { QuestionProcessingPanel } from '@/features/questions/QuestionProcessingPanel'
import type { ProcessingSolutionCardDto, QuestionDto, QuestionProcessingDto } from '@/lib/api'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const HASH = 'b'.repeat(64)
const ALT_HASH = 'c'.repeat(64)

type ProcessingRun = NonNullable<QuestionProcessingDto['run']>

function makeSolutionCard(overrides: Partial<ProcessingSolutionCardDto> = {}): ProcessingSolutionCardDto {
  return {
    completeness: { status: 'analyzable', reasons: [], missing: [], conflicts: [] },
    meaning: {
      objects: ['函数'],
      representations: ['解析式'],
      variables: ['x'],
      quantifiers: [],
      conditions: ['f(x)=x^2-2x'],
      goal: '求最小值',
      fixed_relations: [],
      varying_relations: [],
    },
    entry: '先配方转化为顶点式',
    steps: [
      { id: 'step:1', action: '将 f(x) 配方为 (x-1)^2 - 1', depends_on: [], prerequisites: [], evidence_type: 'derived', evidence_refs: ['stem'] },
    ],
    turning_points: [],
    verification: '代入 x=1 得 f(1)=-1，且 (x-1)^2 >= 0 成立',
    pitfall: '不要把对称轴 x=1 误写为最小值',
    uncertainties: [],
    retrieval_summary: '二次函数配方求最小值。',
    input_missing_fields: [],
    final_answer: { text: '-1', step_ids: ['step:1'] },
    applied_fields: ['answer_text', 'solution_text'],
    ...overrides,
  }
}

function makeRun(overrides: Partial<ProcessingRun> = {}): ProcessingRun {
  return {
    id: 'run-formal-1',
    status: 'ready',
    input_hash: HASH,
    created_at: '2026-12-16T09:00:00Z',
    started_at: '2026-12-16T09:00:01Z',
    finished_at: '2026-12-16T09:00:05Z',
    attempts: 1,
    error_code: null,
    error_message: null,
    protocol_version: 'question-enrichment-v1',
    catalog_version: null,
    mode: 'solution',
    model: { model_name: 'gpt-test', config_version: 3, process_policy_version: 2 },
    result: makeSolutionCard({
      entry: '旧正式思路：直接求导',
      steps: [{ id: 'step:old', action: '旧正式步骤：令 f\'(x)=2x-2=0', depends_on: [], prerequisites: [], evidence_type: 'derived', evidence_refs: ['stem'] }],
      verification: '旧正式验算：二阶导数为正',
      pitfall: '旧正式易错点：忽略定义域',
      final_answer: { text: '旧正式答案 -1', step_ids: ['step:old'] },
    }),
    ...overrides,
  }
}

function makeProcessing(overrides: Partial<QuestionProcessingDto> = {}): QuestionProcessingDto {
  return {
    question_id: 'q-1',
    version: 1,
    input_hash: HASH,
    status: 'ready',
    index_status: 'ready',
    index_error: null,
    settings_url: '/settings/models',
    run: makeRun(),
    preview_run: null,
    ...overrides,
  }
}

function makeQuestion(overrides: Partial<QuestionDto> = {}): QuestionDto {
  return {
    id: 'q-1',
    question_number: 1,
    question_type: 'solution',
    stem_text: '求 f(x)=x^2-2x 的最小值。',
    quality_status: 'active',
    subject: 'math',
    stage: 'high',
    grade: '10',
    difficulty_score: 0.3,
    difficulty_label: '基础',
    paper_count: 0,
    version: 1,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    processing_status: 'ready',
    ...overrides,
  }
}

function serveProcessing(questionId: string, payload: QuestionProcessingDto) {
  server.use(http.get(`${BASE}/questions/${questionId}/processing`, () => HttpResponse.json(payload)))
}

function expectSaveUnavailable() {
  const saveButton = screen.queryByRole('button', { name: '保存解答' })
  if (saveButton) {
    expect(saveButton).toBeDisabled()
  }
}

describe('QuestionProcessingPanel 解答预览与决策', () => {
  it('解答模式确认生成时发送 preview:true，预览排队期间旧正式解答保持不变', async () => {
    const user = userEvent.setup()
    const posts: Array<Record<string, unknown>> = []
    const formalRun = makeRun()
    const queuedPreview = makeRun({ id: 'run-preview-1', status: 'queued', result: null })

    serveProcessing('q-1', makeProcessing({ status: 'ready', run: formalRun, preview_run: null }))
    server.use(http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
      posts.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json(
        makeProcessing({ status: 'ready', run: formalRun, preview_run: queuedPreview }),
        { status: 202 },
      )
    }))

    render(<QuestionProcessingPanel question={makeQuestion()} />)
    expect(await screen.findByText('旧正式答案 -1')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0]).toMatchObject({
      version: 1,
      input_hash: HASH,
      mode: 'solution',
      preview: true,
    })
    // 预览未保存前，旧正式解答仍保持可见
    expect(screen.getByText('旧正式答案 -1')).toBeInTheDocument()
    expect(screen.getByText('旧正式步骤：令 f\'(x)=2x-2=0')).toBeInTheDocument()
  })

  it('预览轮询完成后呈现新解答预览，重开面板仍可见，且不覆盖旧正式解答', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const formalRun = makeRun()
      const previewCard = makeSolutionCard({
        final_answer: { text: '新预览答案 -1', step_ids: ['step:1'] },
        entry: '新预览思路：配方法',
        steps: [{ id: 'step:1', action: '新预览步骤：配方得 (x-1)^2-1', depends_on: [], prerequisites: [], evidence_type: 'derived', evidence_refs: ['stem'] }],
        verification: '新预览验算：x=1 时取 -1',
        pitfall: '新预览易错点：注意符号',
      })
      const runningPreview = makeRun({ id: 'run-preview-poll', status: 'running', result: null })
      const readyPreview = makeRun({ id: 'run-preview-poll', status: 'ready', result: previewCard })

      let currentState = makeProcessing({ status: 'ready', run: formalRun, preview_run: runningPreview })
      server.use(http.get(`${BASE}/questions/q-1/processing`, () => HttpResponse.json(currentState)))

      const first = render(<QuestionProcessingPanel question={makeQuestion()} />)
      expect(await screen.findByText('旧正式答案 -1')).toBeInTheDocument()

      currentState = makeProcessing({ status: 'ready', run: formalRun, preview_run: readyPreview })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2200)
      })

      const previewRegion = await screen.findByRole('region', { name: '新解答预览' })
      expect(previewRegion).toHaveTextContent('新预览答案 -1')
      expect(screen.getByText('旧正式答案 -1')).toBeInTheDocument()

      // 重开面板（卸载后重新挂载），服务端仍返回 preview_run，预览区域仍可见
      first.unmount()
      render(<QuestionProcessingPanel question={makeQuestion()} />)
      const reopenedPreview = await screen.findByRole('region', { name: '新解答预览' })
      expect(reopenedPreview).toHaveTextContent('新预览答案 -1')
      expect(within(reopenedPreview).getByRole('button', { name: '保存解答' })).toBeEnabled()
      expect(within(reopenedPreview).getByRole('button', { name: '不保存' })).toBeEnabled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('新解答预览按参考答案、思路点睛、解题步骤、验算、易错点顺序呈现，且空字段不显示', async () => {
    const formalRun = makeRun()
    const fullPreviewCard = makeSolutionCard({
      final_answer: { text: '预览参考答案 42', step_ids: ['step:1'] },
      entry: '预览思路点睛文本',
      steps: [{ id: 'step:1', action: '预览解题步骤文本', depends_on: [], prerequisites: [], evidence_type: 'derived', evidence_refs: ['stem'] }],
      verification: '预览验算文本',
      pitfall: '预览易错点文本',
    })
    serveProcessing('q-1', makeProcessing({
      status: 'ready',
      run: formalRun,
      preview_run: makeRun({ id: 'run-preview-order', status: 'ready', result: fullPreviewCard }),
    }))

    const first = render(<QuestionProcessingPanel question={makeQuestion()} />)
    const preview = await screen.findByRole('region', { name: '新解答预览' })

    const text = preview.textContent ?? ''
    const positions = [
      text.indexOf('参考答案'),
      text.indexOf('思路点睛'),
      text.indexOf('解题步骤'),
      text.indexOf('验算'),
      text.indexOf('易错点'),
    ]
    expect(positions.every((pos) => pos >= 0)).toBe(true)
    expect(positions[0]).toBeLessThan(positions[1])
    expect(positions[1]).toBeLessThan(positions[2])
    expect(positions[2]).toBeLessThan(positions[3])
    expect(positions[3]).toBeLessThan(positions[4])
    first.unmount()

    // 空字段不显示
    const sparseCard = makeSolutionCard({
      final_answer: null,
      entry: null,
      steps: [],
      verification: '',
      pitfall: null,
    })
    serveProcessing('q-1', makeProcessing({
      status: 'ready',
      run: formalRun,
      preview_run: makeRun({ id: 'run-preview-sparse', status: 'ready', result: sparseCard }),
    }))

    render(<QuestionProcessingPanel question={makeQuestion()} />)
    const sparsePreview = await screen.findByRole('region', { name: '新解答预览' })
    expect(within(sparsePreview).queryByText('参考答案')).not.toBeInTheDocument()
    expect(within(sparsePreview).queryByText('思路点睛')).not.toBeInTheDocument()
    expect(within(sparsePreview).queryByText('解题步骤')).not.toBeInTheDocument()
    expect(within(sparsePreview).queryByText('验算')).not.toBeInTheDocument()
    expect(within(sparsePreview).queryByText('易错点')).not.toBeInTheDocument()
  })

  it('点击「保存解答」发送 save 决策并用新 detail 替换正式解答', async () => {
    const user = userEvent.setup()
    const changed = vi.fn(async () => {})
    const decisions: Array<{ runId: string; body: Record<string, unknown> }> = []
    const formalRun = makeRun()
    const previewCard = makeSolutionCard({
      final_answer: { text: '已保存的新答案 99', step_ids: ['step:1'] },
      steps: [{ id: 'step:1', action: '已保存的新步骤', depends_on: [], prerequisites: [], evidence_type: 'derived', evidence_refs: ['stem'] }],
    })
    const previewRun = makeRun({ id: 'run-preview-save', status: 'ready', result: previewCard })
    const savedDetail = makeProcessing({
      status: 'ready',
      run: { ...previewRun, id: 'run-preview-save' },
      preview_run: null,
    })

    serveProcessing('q-1', makeProcessing({ status: 'ready', run: formalRun, preview_run: previewRun }))
    server.use(http.post(`${BASE}/questions/q-1/processing/:runId/decision`, async ({ params, request }) => {
      decisions.push({
        runId: String(params.runId),
        body: await request.json() as Record<string, unknown>,
      })
      return HttpResponse.json(savedDetail)
    }))

    render(<QuestionProcessingPanel question={makeQuestion()} onQuestionChanged={changed} />)
    const preview = await screen.findByRole('region', { name: '新解答预览' })
    expect(screen.getByText('旧正式答案 -1')).toBeInTheDocument()

    await user.click(within(preview).getByRole('button', { name: '保存解答' }))

    await waitFor(() => expect(decisions).toHaveLength(1))
    expect(decisions[0]).toEqual({
      runId: 'run-preview-save',
      body: { action: 'save', version: 1, input_hash: HASH },
    })
    await waitFor(() => expect(screen.queryByRole('region', { name: '新解答预览' })).not.toBeInTheDocument())
    expect(await screen.findByText('已保存的新答案 99')).toBeInTheDocument()
    expect(screen.queryByText('旧正式答案 -1')).not.toBeInTheDocument()
    await waitFor(() => expect(changed).toHaveBeenCalled())
  })

  it('点击「不保存」发送 discard 决策，关闭预览且旧正式解答保持不变', async () => {
    const user = userEvent.setup()
    const decisions: Array<{ runId: string; body: Record<string, unknown> }> = []
    const formalRun = makeRun()
    const previewCard = makeSolutionCard({
      final_answer: { text: '将被丢弃的预览答案', step_ids: ['step:1'] },
    })
    const previewRun = makeRun({ id: 'run-preview-discard', status: 'ready', result: previewCard })

    serveProcessing('q-1', makeProcessing({ status: 'ready', run: formalRun, preview_run: previewRun }))
    server.use(http.post(`${BASE}/questions/q-1/processing/:runId/decision`, async ({ params, request }) => {
      decisions.push({
        runId: String(params.runId),
        body: await request.json() as Record<string, unknown>,
      })
      return HttpResponse.json(makeProcessing({ status: 'ready', run: formalRun, preview_run: null }))
    }))

    render(<QuestionProcessingPanel question={makeQuestion()} />)
    const preview = await screen.findByRole('region', { name: '新解答预览' })
    await user.click(within(preview).getByRole('button', { name: '不保存' }))

    await waitFor(() => expect(decisions).toHaveLength(1))
    expect(decisions[0]).toEqual({
      runId: 'run-preview-discard',
      body: { action: 'discard', version: 1, input_hash: HASH },
    })
    await waitFor(() => expect(screen.queryByRole('region', { name: '新解答预览' })).not.toBeInTheDocument())
    expect(screen.queryByText('将被丢弃的预览答案')).not.toBeInTheDocument()
    expect(screen.getByText('旧正式答案 -1')).toBeInTheDocument()
  })

  it('needs_review、stale 与 failed 状态的预览均不可保存，failed 时可重新生成', async () => {
    const user = userEvent.setup()
    const formalRun = makeRun()
    const decisionPosts: unknown[] = []
    server.use(http.post(`${BASE}/questions/q-1/processing/:runId/decision`, async ({ request }) => {
      decisionPosts.push(await request.json())
      return HttpResponse.json(makeProcessing())
    }))

    // 1) needs_review
    serveProcessing('q-1', makeProcessing({
      status: 'ready',
      run: formalRun,
      preview_run: makeRun({
        id: 'run-preview-review',
        status: 'needs_review',
        result: makeSolutionCard({
          completeness: { status: 'needs_review', reasons: ['条件不足'], missing: ['定义域'], conflicts: [] },
        }),
      }),
    }))
    const view1 = render(<QuestionProcessingPanel question={makeQuestion()} />)
    await screen.findByRole('region', { name: '新解答预览' })
    expectSaveUnavailable()
    view1.unmount()

    // 2) stale（状态或 input_hash 过期）
    serveProcessing('q-1', makeProcessing({
      status: 'ready',
      run: formalRun,
      preview_run: makeRun({
        id: 'run-preview-stale',
        status: 'stale',
        input_hash: ALT_HASH,
        result: makeSolutionCard(),
      }),
    }))
    const view2 = render(<QuestionProcessingPanel question={makeQuestion()} />)
    await screen.findByText('旧正式答案 -1')
    expectSaveUnavailable()
    view2.unmount()

    // 3) failed：不可保存，且可再次发起生成
    const generatePosts: Array<Record<string, unknown>> = []
    serveProcessing('q-1', makeProcessing({
      status: 'ready',
      run: formalRun,
      preview_run: makeRun({
        id: 'run-preview-failed',
        status: 'failed',
        error_code: 'MODEL_TIMEOUT',
        error_message: '预览生成超时',
        result: null,
      }),
    }))
    server.use(http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
      generatePosts.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json(
        makeProcessing({ status: 'ready', run: formalRun, preview_run: makeRun({ id: 'run-preview-retry', status: 'queued', result: null }) }),
        { status: 202 },
      )
    }))

    render(<QuestionProcessingPanel question={makeQuestion()} />)
    expect(await screen.findByText(/预览生成超时/)).toBeInTheDocument()
    expectSaveUnavailable()

    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))
    await waitFor(() => expect(generatePosts).toHaveLength(1))
    expect(generatePosts[0]).toMatchObject({ mode: 'solution', preview: true })
    expect(decisionPosts).toHaveLength(0)
  })

  it('决策接口失败时保留预览与报错信息，允许用户重试保存成功', async () => {
    const user = userEvent.setup()
    const formalRun = makeRun()
    const previewCard = makeSolutionCard({
      final_answer: { text: '重试后保存的答案', step_ids: ['step:1'] },
    })
    const previewRun = makeRun({ id: 'run-preview-err', status: 'ready', result: previewCard })
    let attempt = 0

    serveProcessing('q-1', makeProcessing({ status: 'ready', run: formalRun, preview_run: previewRun }))
    server.use(http.post(`${BASE}/questions/q-1/processing/run-preview-err/decision`, () => {
      attempt += 1
      if (attempt === 1) {
        return HttpResponse.json(
          { error: { code: 'INTERNAL_ERROR', message: '保存解答失败，请重试', request_id: 'r1', trace_id: 'r1' } },
          { status: 503 },
        )
      }
      return HttpResponse.json(makeProcessing({ status: 'ready', run: previewRun, preview_run: null }))
    }))

    render(<QuestionProcessingPanel question={makeQuestion()} />)
    const preview = await screen.findByRole('region', { name: '新解答预览' })
    await user.click(within(preview).getByRole('button', { name: '保存解答' }))

    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: '新解答预览' })).toHaveTextContent('重试后保存的答案')

    await user.click(within(screen.getByRole('region', { name: '新解答预览' })).getByRole('button', { name: '保存解答' }))
    await waitFor(() => expect(screen.queryByRole('region', { name: '新解答预览' })).not.toBeInTheDocument())
    expect(await screen.findByText('重试后保存的答案')).toBeInTheDocument()
    expect(attempt).toBe(2)
  })

  it('切换题目或版本时隔离预览与异步响应，防止串题', async () => {
    let resolveQ1!: (value: Response) => void
    const q1Promise = new Promise<Response>((resolve) => { resolveQ1 = resolve })
    const q1Preview = makeRun({
      id: 'run-q1-preview',
      status: 'ready',
      result: makeSolutionCard({ final_answer: { text: '第一题专属预览答案', step_ids: ['step:1'] } }),
    })
    const q2Formal = makeRun({
      id: 'run-q2-formal',
      status: 'ready',
      result: makeSolutionCard({ final_answer: { text: '第二题正式答案', step_ids: ['step:1'] } }),
    })

    server.use(
      http.get(`${BASE}/questions/q-1/processing`, () => q1Promise),
      http.get(`${BASE}/questions/q-2/processing`, () => HttpResponse.json(makeProcessing({
        question_id: 'q-2',
        version: 1,
        run: q2Formal,
        preview_run: null,
      }))),
    )

    const { rerender } = render(<QuestionProcessingPanel question={makeQuestion({ id: 'q-1', version: 1 })} />)
    rerender(<QuestionProcessingPanel question={makeQuestion({ id: 'q-2', version: 1 })} />)

    expect(await screen.findByText('第二题正式答案')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '新解答预览' })).not.toBeInTheDocument()

    // 第一题的在途响应晚到时，不得污染第二题界面
    resolveQ1(HttpResponse.json(makeProcessing({
      question_id: 'q-1',
      version: 1,
      preview_run: q1Preview,
    })))

    await waitFor(() => {
      expect(screen.queryByText('第一题专属预览答案')).not.toBeInTheDocument()
    })
    expect(screen.queryByRole('region', { name: '新解答预览' })).not.toBeInTheDocument()
    expect(screen.getByText('第二题正式答案')).toBeInTheDocument()
  })

  it('生成请求到达服务器但回包丢失后，显式刷新可找回预览，点击不保存后再生成必须使用新幂等键', async () => {
    const user = userEvent.setup()
    const formalRun = makeRun()
    const recoveredPreview = makeRun({
      id: 'run-preview-recovered',
      status: 'ready',
      result: makeSolutionCard({ final_answer: { text: '刷新找回的预览答案', step_ids: ['step:1'] } }),
    })
    const nextPreview = makeRun({
      id: 'run-preview-next',
      status: 'queued',
      result: null,
    })
    const posts: Array<Record<string, unknown>> = []
    let currentState = makeProcessing({ status: 'ready', run: formalRun, preview_run: null })

    server.use(
      http.get(`${BASE}/questions/q-1/processing`, () => HttpResponse.json(currentState)),
      http.post(`${BASE}/questions/q-1/processing`, async ({ request }) => {
        const body = await request.json() as Record<string, unknown>
        posts.push(body)
        if (posts.length === 1) {
          // 请求已到达服务端并产生预览，但回包丢失
          currentState = makeProcessing({ status: 'ready', run: formalRun, preview_run: recoveredPreview })
          return HttpResponse.error()
        }
        currentState = makeProcessing({ status: 'ready', run: formalRun, preview_run: nextPreview })
        return HttpResponse.json(currentState, { status: 202 })
      }),
      http.post(`${BASE}/questions/q-1/processing/run-preview-recovered/decision`, () => {
        currentState = makeProcessing({ status: 'ready', run: formalRun, preview_run: null })
        return HttpResponse.json(currentState)
      }),
    )

    render(<QuestionProcessingPanel question={makeQuestion()} />)
    expect(await screen.findByText('旧正式答案 -1')).toBeInTheDocument()

    // 首次提交：回包丢失
    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    let dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))
    await waitFor(() => expect(posts).toHaveLength(1))
    expect(await within(dialog).findByRole('alert')).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: '返回' }))

    // 显式刷新找回预览
    await user.click(screen.getByRole('button', { name: '刷新生成状态' }))
    const preview = await screen.findByRole('region', { name: '新解答预览' })
    expect(preview).toHaveTextContent('刷新找回的预览答案')

    // 点击不保存
    await user.click(within(preview).getByRole('button', { name: '不保存' }))
    await waitFor(() => expect(screen.queryByRole('region', { name: '新解答预览' })).not.toBeInTheDocument())

    // 再次生成必须使用新幂等键
    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认生成' }))
    await waitFor(() => expect(posts).toHaveLength(2))
    expect(posts[1].idempotency_key).not.toBe(posts[0].idempotency_key)
    expect(posts[1]).toMatchObject({ mode: 'solution', preview: true })
  })
})
