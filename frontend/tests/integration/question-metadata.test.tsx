import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { QuestionMetadataPanel } from '@/features/questions/QuestionMetadataPanel'
import type { QuestionDto, QuestionMetadataDto, MetadataRunDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const question: QuestionDto = {
  id: 'q-1', question_number: 12, question_type: 'choice', stem_text: '求函数值', quality_status: 'active',
  subject: 'math', stage: null, grade: null, difficulty_score: null, difficulty_label: null,
  paper_count: 0, version: 3, created_at: '2026-10-05T00:00:00Z', updated_at: '2026-10-05T00:00:00Z',
  options_json: null, answer_text: null, solution_text: null, formulas: null, figures: null,
  content_fingerprint: 'abc', knowledge_points: [],
}
const dimension = { review_status: 'none', applicability: 'none', current_assessment: null, current_source: null, legacy: false, calibration_status: null, stale: false, latest_suggestion: null, latest_decision: null }
const metadata: QuestionMetadataDto = {
  question_id: 'q-1', version: 3, has_metadata: false, legacy: false,
  dimensions: { knowledge: dimension, difficulty: dimension }, latest_run: null,
  assessment_history: [], decision_history: [],
}
const baseRun: MetadataRunDto = {
  run_id: 'r-1', question_id: 'q-1', status: 'running', course_scope: 'hs_required', question_version: 3,
  error_code: null, error_message: null, stop_reason: null,
  budget: { max_calls: 4, used_calls: 1, remaining_calls: 3 }, assessment: null,
}
let currentRun: MetadataRunDto
let creates: Array<{ question_version: number; course_scope: string; idempotency_key: string }>
let reads: number
beforeEach(() => {
  currentRun = { ...baseRun }
  creates = []
  reads = 0
  server.use(
    http.get(`${BASE}/questions/:id/metadata`, ({ params }) => HttpResponse.json({ ...metadata, question_id: params.id })),
    http.post(`${BASE}/questions/:id/metadata-runs`, async ({ request }) => {
      creates.push(await request.json() as typeof creates[number])
      return HttpResponse.json({ question_id: 'q-1', run_id: 'r-1', status: currentRun.status, reused: true, dispatched: true }, { status: 202 })
    }),
    http.get(`${BASE}/questions/:id/metadata-runs/:run`, () => { reads++; return HttpResponse.json(currentRun) }),
    http.post(`${BASE}/questions/:id/metadata-runs/:run/cancel`, () => {
      currentRun = { ...currentRun, status: 'cancelled' }
      return HttpResponse.json({ run_id: 'r-1', question_id: 'q-1', status: 'cancelled', cancelled: true })
    }),
  )
})
async function start() {
  const user = userEvent.setup()
  await screen.findByText('尚未发起分析。')
  await user.click(screen.getByRole('button', { name: /知识点与难度/ }))
  expect(screen.getByRole('button', { name: '发起分析' })).toBeDisabled()
  await user.selectOptions(screen.getByLabelText('课程范围'), 'hs_required')
  await user.click(screen.getByRole('button', { name: '发起分析' }))
  return user
}
const changed = vi.fn(async () => {})

describe('题目元数据分析面板', () => {
  it('默认折叠，未分析时不展示复核和空历史，收起后保留选择的范围', async () => {
    const user = userEvent.setup()
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    const toggle = await screen.findByRole('button', { name: /知识点与难度.*未分析/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('combobox')).toBeNull()
    await user.click(toggle)
    expect(screen.queryByRole('region', { name: '人工复核' })).toBeNull()
    expect(screen.queryByRole('region', { name: '元数据历史' })).toBeNull()
    await user.selectOptions(screen.getByLabelText('课程范围'), 'hs_required')
    await user.click(toggle)
    await user.click(toggle)
    expect(screen.getByLabelText('课程范围')).toHaveValue('hs_required')
    expect(creates).toHaveLength(0)
  })

  it('requires explicit scope, accepts 202 reuse and cancels without applying suggestions', async () => {
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    const user = await start()
    expect(await screen.findByText('已复用相同输入的分析任务。')).toBeVisible()
    expect(creates[0]).toMatchObject({ question_version: 3, course_scope: 'hs_required' })
    expect(creates[0].idempotency_key).toBeTruthy()
    await user.click(await screen.findByRole('button', { name: '取消分析' }))
    expect(await screen.findByText('任务状态：已取消')).toBeVisible()
    expect(screen.queryByRole('button', { name: '取消分析' })).toBeNull()
    expect(screen.queryByRole('button', { name: '确认应用' })).toBeNull()
  })

  it.each([
    ['METADATA_CONFIG_DISABLED', '元数据分析功能尚未开启'],
    ['METADATA_CATALOG_UNAVAILABLE', '高中数学目录尚未发布'],
    ['METADATA_MODEL_UNAVAILABLE', '元数据模型未配置或不可用'],
  ])('diagnoses %s', async (code, message) => {
    server.use(http.post(`${BASE}/questions/:id/metadata-runs`, () => HttpResponse.json({ error: { code, message: '不可用' } }, { status: code === 'METADATA_CONFIG_DISABLED' ? 409 : 503 })))
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await start()
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    expect(screen.getByRole('button', { name: '发起分析' })).toBeEnabled()
  })

  it('retries a failed run with a new idempotency key', async () => {
    currentRun = { ...baseRun, status: 'failed', error_message: '模型超时' }
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    const user = await start()
    expect(await screen.findByText('停止原因：模型超时')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '重新分析' }))
    await waitFor(() => expect(creates).toHaveLength(2))
    expect(creates[0].idempotency_key).not.toBe(creates[1].idempotency_key)
  })

  it('分开展示已确认考点与新建议，旧八维不展示分数且提示暂无三维评估', async () => {
    const confirmed = {
      id: 'current', source: 'model', calibration_status: 'uncalibrated', difficulty_final_score: 39,
      difficulty_label: '正式难度不应出现', difficulty_total_score: '38.75',
    }
    server.use(http.get(`${BASE}/questions/:id/metadata`, () => HttpResponse.json({
      ...metadata, has_metadata: true, dimensions: {
        knowledge: { ...dimension, review_status: 'confirmed', applicability: 'current', current_assessment: confirmed,
          entries: [{ stable_id: 'hs.sequence', role: 'core', category: 'knowledge', sub_question: '2' }],
          latest_suggestion: { ...confirmed, id: 'new' } },
        difficulty: { ...dimension, review_status: 'confirmed', applicability: 'current', current_assessment: confirmed, calibration_status: 'uncalibrated' },
      },
    })))
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await userEvent.click(await screen.findByRole('button', { name: /已确认 1 项核心知识/ }))
    const current = screen.getByRole('region', { name: '当前确认结果' })
    expect(current).toHaveTextContent('hs.sequence')
    expect(current).toHaveTextContent('小问 2')
    expect(current).not.toHaveTextContent('未校准估计分')
    expect(current).not.toHaveTextContent('39')
    expect(current).not.toHaveTextContent('正式难度不应出现')
    expect(screen.getByText(/暂无三维评估/)).toBeVisible()
    expect(screen.getByRole('region', { name: '分析建议' })).not.toHaveTextContent('hs.sequence')
    expect(creates).toHaveLength(0)
  })

  it('polls to terminal state, hides legacy eight-dim scores and evidence while keeping knowledge, then stops polling', async () => {
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await start()
    await screen.findByText('任务状态：分析中')
    const names = ['知识跨度', '推理深度', '方法入口', '条件转化', '计算负担', '分类讨论', '表征切换', '陷阱密度']
    currentRun = { ...baseRun, status: 'succeeded', assessment: {
      assessment_id: 'a-1', source: 'model', calibration_status: 'uncalibrated', difficulty_total_score: '12.5', difficulty_final_score: 13,
      difficulty_label: '不应出现的正式标签', evidence: null, issues: [],
      knowledge_entries: [{ stable_id: 'hs.function', category: 'knowledge', role: 'core', evidence: [{ type: 'source', ref: 'stem' }] }],
      difficulty_dimensions: names.map((name, index) => ({ key: String(index), name, level: 'L1', uncertain: false, score: '1.25', max_score: '5', evidence_type: 'derived', evidence_ref: 'step-1', note: null })),
    } }
    await waitFor(() => expect(screen.getByText('任务状态：分析完成（仅建议）')).toBeVisible(), { timeout: 4000 })
    expect(screen.queryByText(/未校准估计分/)).toBeNull()
    expect(screen.queryByText(/不应出现的正式标签/)).toBeNull()
    expect(screen.getByText('来源证据：stem')).toBeVisible()
    expect(screen.queryByText('模型推导（非原文事实）：step-1')).toBeNull()
    expect(screen.queryByText('知识跨度')).toBeNull()
    expect(screen.getByText(/暂无三维评估/)).toBeVisible()
    const count = reads
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 2150)) })
    expect(reads).toBe(count)
  })

  it('旧确认已过期时仍可复核本次自动生成的新知识点和难度', async () => {
    const suggestion = {
      id: 'new', source: 'model', legacy: false, run_id: 'r-1',
      difficulty_scheme: 'matrix_v2', difficulty_total_score: null, difficulty_final_score: null, difficulty_label: '中等',
      calibration_status: 'uncalibrated',
    }
    const matrixDimensions = [
      { key: 'knowledge', name: '知识综合度', level: 'L2', uncertain: false, score: null, max_score: null, evidence_type: 'source', evidence_ref: 'stem', note: null },
      { key: 'computation', name: '运算复杂度', level: 'L1', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:1', note: null },
      { key: 'thinking', name: '思维转化度', level: 'L2', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:2', note: null },
    ]
    currentRun = { ...baseRun, status: 'succeeded', assessment: {
      assessment_id: 'new', source: 'model', calibration_status: 'uncalibrated',
      difficulty_scheme: 'matrix_v2', difficulty_total_score: null, difficulty_final_score: null,
      difficulty_label: '中等', evidence: null, issues: [], difficulty_dimensions: matrixDimensions,
      knowledge_entries: [{ stable_id: 'hs.new', role: 'core', category: 'knowledge' }],
    } }
    server.use(http.get(`${BASE}/questions/:id/metadata`, () => HttpResponse.json({
      ...metadata, generated_with_solution: true, latest_run: { id: 'r-1', status: 'succeeded' },
      dimensions: {
        knowledge: { ...dimension, review_status: 'confirmed', stale: true, applicability: 'stale', fresh_suggestion: true,
          current_assessment: { ...suggestion, id: 'old' }, entries: [{ stable_id: 'hs.old', role: 'core', category: 'knowledge' }], latest_suggestion: suggestion },
        difficulty: {
          ...dimension, review_status: 'suggested', auto_filled: true, current_assessment: suggestion, latest_suggestion: suggestion,
          difficulty: { scheme: 'matrix_v2', dimensions: matrixDimensions, total_score: null, final_score: null, label: '中等', uncertain_dimensions: [] },
        },
      },
    })))
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await userEvent.click(await screen.findByRole('button', { name: /知识点与难度.*待复核/ }))
    expect(await screen.findByText('hs.new', {}, { timeout: 3000 })).toBeVisible()
    expect(screen.queryByText('hs.old')).toBeNull()
    expect(screen.getByText('难度评估已自动补入')).toBeVisible()
    expect(screen.getByText(/请复核下方新建议/)).toBeVisible()
    expect(screen.getAllByRole('radio', { name: '确认建议' })).toHaveLength(2)
    screen.getAllByRole('radio', { name: '确认建议' }).forEach((radio) => expect(radio).toBeEnabled())
    expect(creates).toHaveLength(0)
  })

  it('marks stale and legacy and displays provided histories', async () => {
    server.use(http.get(`${BASE}/questions/:id/metadata`, () => HttpResponse.json({
      ...metadata, legacy: true,
      dimensions: { knowledge: { ...dimension, stale: true, applicability: 'stale' }, difficulty: dimension },
      assessment_history: [{ id: 'old-assessment', source: 'legacy', question_version: 1, created_at: '2026-10-01T00:00:00Z', difficulty_final_score: null, calibration_status: null, legacy: true }],
      decision_history: [{ id: 'decision-1', dimension: 'knowledge', action: 'skip', reason: '证据不足', created_at: '2026-10-01T00:00:00Z' }],
    })))
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await userEvent.click(screen.getByRole('button', { name: /知识点与难度/ }))
    expect(await screen.findByText(/历史元数据，未按新规则验证/)).toBeVisible()
    expect(screen.getByRole('button', { name: /知识点与难度.*结果已过期/ })).toBeVisible()
    expect(screen.getByText(/结果已过期，不再适用于当前题目/)).toBeVisible()
    expect(within(screen.getByRole('region', { name: '元数据历史' })).getByText(/old-assessment/)).toBeVisible()
    expect(screen.getByText(/知识点跳过.*证据不足/)).toBeVisible()
  })

  it('aborts late requests on question switch and cleans polling on unmount', async () => {
    const abortSpy = vi.spyOn(AbortController.prototype, 'abort')
    let release: (() => void) | undefined
    const gate = new Promise<void>((resolve) => { release = resolve })
    server.use(http.get(`${BASE}/questions/q-1/metadata-runs/:run`, async () => {
      await gate
      return HttpResponse.json({ ...baseRun, error_message: '旧题目错误' })
    }))
    const mounted = render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await start()
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)) })
    mounted.rerender(<QuestionMetadataPanel question={{ ...question, id: 'q-2' }} onQuestionChanged={changed} />)
    await screen.findByText('尚未发起分析。')
    release?.()
    expect(abortSpy).toHaveBeenCalled()
    abortSpy.mockRestore()
    expect(screen.queryByText(/旧题目错误/)).toBeNull()
    expect(screen.getByLabelText('课程范围')).toHaveValue('')
    mounted.unmount()
    const count = reads
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 2100)) })
    expect(reads).toBe(count)
  })

  it('analysis_enabled 明确为 false 时禁用课程范围与发起分析，并说明原因', async () => {
    server.use(http.get(`${BASE}/questions/:id/metadata`, () => HttpResponse.json({ ...metadata, analysis_enabled: false })))
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await screen.findByText('尚未发起分析。')
    await userEvent.click(screen.getByRole('button', { name: /知识点与难度/ }))

    expect(await screen.findByText('独立评分尚未开启，请启用 METADATA_ANALYSIS_ENABLED。')).toBeVisible()
    expect(screen.getByLabelText('课程范围')).toBeDisabled()
    expect(screen.getByRole('button', { name: '发起分析' })).toBeDisabled()
    expect(creates).toHaveLength(0)
  })

  it('缺省 analysis_enabled 时按旧接口兼容，可正常选择范围并发起分析', async () => {
    const user = userEvent.setup()
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await screen.findByText('尚未发起分析。')
    await user.click(screen.getByRole('button', { name: /知识点与难度/ }))

    expect(screen.queryByText(/独立评分尚未开启/)).toBeNull()
    expect(screen.getByLabelText('课程范围')).toBeEnabled()
    await user.selectOptions(screen.getByLabelText('课程范围'), 'hs_required')
    await user.click(screen.getByRole('button', { name: '发起分析' }))

    await waitFor(() => expect(creates).toHaveLength(1))
    expect(creates[0]).toMatchObject({ question_version: 3, course_scope: 'hs_required' })
  })

  it('新三维矩阵难度展示难度标签与三维明细，不展示分值或八维字样', async () => {
    const matrixAssessment = {
      id: 'm-1',
      source: 'model',
      created_at: '2026-12-16T00:00:00Z',
      question_version: 3,
      input_hash: 'hash-m-1',
      calibration_status: 'uncalibrated',
      legacy: false,
      run_id: 'r-m-1',
      parent_assessment_id: null,
      difficulty_scheme: 'matrix_v2',
      difficulty_total_score: null,
      difficulty_final_score: null,
      difficulty_label: '较难',
      issues: null,
    }
    const matrixDimensions = [
      { key: 'knowledge', name: '知识综合度', level: 'L2', uncertain: false, score: null, max_score: null, evidence_type: 'source', evidence_ref: 'stem', note: '综合两章' },
      { key: 'computation', name: '运算复杂度', level: 'L1', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:1', note: '常规运算' },
      { key: 'thinking', name: '思维转化度', level: 'L3', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:2', note: '构造辅助函数' },
    ]
    server.use(http.get(`${BASE}/questions/:id/metadata`, () => HttpResponse.json({
      ...metadata,
      has_metadata: true,
      dimensions: {
        knowledge: { ...dimension },
        difficulty: {
          ...dimension,
          review_status: 'confirmed',
          applicability: 'current',
          calibration_status: 'uncalibrated',
          current_assessment: matrixAssessment,
          difficulty: {
            scheme: 'matrix_v2',
            dimensions: matrixDimensions,
            total_score: null,
            final_score: null,
            label: '较难',
            uncertain_dimensions: [],
          },
        },
      },
    })))
    render(<QuestionMetadataPanel question={{ ...question, difficulty_label: '较难', difficulty_score: null }} onQuestionChanged={changed} />)
    await userEvent.click(await screen.findByRole('button', { name: /知识点与难度/ }))

    expect(await screen.findByText('知识综合度')).toBeVisible()
    expect(screen.getByText('运算复杂度')).toBeVisible()
    expect(screen.getByText('思维转化度')).toBeVisible()
    expect(within(screen.getByRole('region', { name: '当前确认结果' })).getByText(/较难/)).toBeVisible()
    expect(screen.queryByText(/八维/)).not.toBeInTheDocument()
  })

  it('课程范围优先回填 generated_course_scope，显式 null 不退回历史，未提供时回退试评且切题隔离', async () => {
    const pilotQuestion: QuestionDto = {
      ...question,
      id: 'q-1',
      pilot_solution: {
        n: 1,
        batch: 'b1',
        version: 3,
        answer: 'A',
        entry: '',
        steps: [],
        verification: '',
        pitfall: '',
        recheck: '',
        knowledge: [],
        methods: [],
        difficulty: [],
        score: null,
        correction: null,
        review_owner: null,
        review_reasons: [],
        options_json: null,
        answer_text: null,
        solution_text: null,
        figures: [],
        assessment_scope: 'hs_required',
      },
    }
    server.use(
      http.get(`${BASE}/questions/:id/metadata`, ({ params }) => {
        const id = String(params.id)
        if (id === 'q-1') {
          return HttpResponse.json({
            ...metadata,
            question_id: 'q-1',
            generated_course_scope: 'hs_required_plus_selective',
            latest_run: { id: 'r-hist', status: 'succeeded', course_scope: 'hs_required', created_at: '2026-10-05T00:00:00Z', error_code: null, stop_reason: null },
          })
        }
        if (id === 'q-2') {
          return HttpResponse.json({
            ...metadata,
            question_id: 'q-2',
            generated_course_scope: null,
            latest_run: { id: 'r-hist-2', status: 'succeeded', course_scope: 'hs_required', created_at: '2026-10-05T00:00:00Z', error_code: null, stop_reason: null },
          })
        }
        return HttpResponse.json({
          ...metadata,
          question_id: 'q-3',
          latest_run: { id: 'r-hist-3', status: 'succeeded', course_scope: 'hs_required_plus_selective', created_at: '2026-10-05T00:00:00Z', error_code: null, stop_reason: null },
        })
      }),
      http.get(`${BASE}/questions/:id/metadata-runs/:run`, ({ params }) => HttpResponse.json({
        ...baseRun,
        run_id: String(params.run),
        question_id: String(params.id),
        status: 'succeeded',
        course_scope: String(params.id) === 'q-3' ? 'hs_required_plus_selective' : 'hs_required',
      })),
    )

    // 1. view.generated_course_scope 有值时优先回填，不被 latest_run.course_scope 或 pilot_solution.assessment_scope 覆盖
    const mounted = render(<QuestionMetadataPanel question={pilotQuestion} onQuestionChanged={changed} />)
    await userEvent.click(await screen.findByRole('button', { name: /知识点与难度/ }))
    await waitFor(() => expect(screen.getByLabelText('课程范围')).toHaveValue('hs_required_plus_selective'))

    // 手动选择覆盖回填
    await userEvent.selectOptions(screen.getByLabelText('课程范围'), 'hs_required')
    expect(screen.getByLabelText('课程范围')).toHaveValue('hs_required')

    // 2. 切题至 q-2：隔离手动选择，且显式 generated_course_scope: null 不退回历史或试评
    mounted.rerender(<QuestionMetadataPanel question={{ ...pilotQuestion, id: 'q-2' }} onQuestionChanged={changed} />)
    await waitFor(() => expect(screen.getByLabelText('课程范围')).toHaveValue(''))

    // 3. 切题至 q-3：未提供 generated_course_scope 时使用同版本 question.pilot_solution.assessment_scope
    mounted.rerender(<QuestionMetadataPanel question={{ ...pilotQuestion, id: 'q-3' }} onQuestionChanged={changed} />)
    await waitFor(() => expect(screen.getByLabelText('课程范围')).toHaveValue('hs_required'))
  })

  it('保留生成难度与知识点按钮，并隔离展示已确认与新建议的中文知识点及解题方法', async () => {
    const actions = document.createElement('div')
    document.body.appendChild(actions)
    try {
      server.use(
        http.get(`${BASE}/questions/:id/metadata`, () => HttpResponse.json({
          ...metadata,
          has_metadata: true,
          latest_run: {
            id: 'r-new',
            status: 'succeeded',
            course_scope: 'hs_required',
            created_at: '2026-12-16T00:00:00Z',
            error_code: null,
            stop_reason: null,
          },
          dimensions: {
            knowledge: {
              ...dimension,
              review_status: 'confirmed',
              applicability: 'current',
              current_assessment: {
                id: 'a-confirmed',
                source: 'manual',
                calibration_status: null,
                difficulty_label: null,
                difficulty_total_score: null,
                difficulty_final_score: null,
                run_id: 'r-old',
              },
              entries: [
                {
                  stable_id: 'hs.set_logic.set.membership',
                  name: '元素与集合的关系',
                  role: 'core',
                  category: 'knowledge',
                  sub_question: '1',
                },
              ],
              methods: [
                {
                  stable_id: 'hs.methods.substitution',
                  name: '换元法',
                  sub_question: '1',
                  evidence_refs: ['stem'],
                },
              ],
              latest_suggestion: {
                id: 'a-new',
                source: 'model',
                calibration_status: 'uncalibrated',
                difficulty_label: null,
                difficulty_total_score: null,
                difficulty_final_score: null,
                run_id: 'r-new',
              },
            },
            difficulty: { ...dimension },
          },
        })),
        http.get(`${BASE}/questions/:id/metadata-runs/:run`, ({ params }) => HttpResponse.json({
          ...baseRun,
          run_id: String(params.run),
          status: 'succeeded',
          assessment: {
            assessment_id: 'a-new',
            source: 'model',
            calibration_status: 'uncalibrated',
            difficulty_scheme: 'matrix_v2',
            difficulty_total_score: null,
            difficulty_final_score: null,
            difficulty_label: '中等',
            issues: [],
            evidence: {
              methods: [
                {
                  stable_id: 'hs.methods.undetermined_coefficient',
                  name: '待定系数法',
                  sub_question: '2',
                  evidence_refs: ['stem'],
                },
              ],
              unmapped_concepts: [
                {
                  name: '柯西不等式',
                  evidence_refs: ['stem'],
                  candidates: [],
                },
              ],
            },
            knowledge_entries: [
              {
                stable_id: 'hs.function.concept',
                name: '函数概念',
                category: 'knowledge',
                role: 'core',
                evidence: [{ type: 'source', ref: 'stem' }],
              },
            ],
            difficulty_dimensions: [],
          },
        })),
      )

      render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} actions={actions} />)
      expect(await screen.findByRole('button', { name: '生成难度与知识点' })).toBeVisible()
      await userEvent.click(await screen.findByRole('button', { name: /知识点与难度/ }))

      const currentRegion = await screen.findByRole('region', { name: '当前确认结果' })
      expect(currentRegion).toHaveTextContent('元素与集合的关系')
      expect(currentRegion).toHaveTextContent('换元法')
      expect(currentRegion).not.toHaveTextContent('函数概念')
      expect(currentRegion).not.toHaveTextContent('待定系数法')

      const suggestionRegion = screen.getByRole('region', { name: '分析建议' })
      expect(suggestionRegion).toHaveTextContent('函数概念')
      expect(suggestionRegion).toHaveTextContent('待定系数法')
      expect(suggestionRegion).not.toHaveTextContent('元素与集合的关系')
      expect(suggestionRegion).not.toHaveTextContent('换元法')
      expect(screen.getByText(/目录未收录，待核对：柯西不等式/)).toBeVisible()
    } finally {
      actions.remove()
    }
  })
})
