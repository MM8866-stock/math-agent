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
const summaryDefaults = {
  created_at: question.created_at, question_version: 3, input_hash: 'hash', legacy: false,
  run_id: null, parent_assessment_id: null, issues: null,
}
const dimension = {
  review_status: 'none', applicability: 'none', current_assessment: null, current_source: null,
  legacy: false, calibration_status: null, stale: false, latest_suggestion: null, latest_decision: null,
}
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
let currentMetadata: QuestionMetadataDto
let creates: Array<{ question_version: number; course_scope: string; idempotency_key: string }>
let reads: number

beforeEach(() => {
  currentRun = { ...baseRun }
  currentMetadata = { ...metadata }
  creates = []
  reads = 0
  server.use(
    http.get(`${BASE}/questions/:id/metadata`, ({ params }) => HttpResponse.json({ ...currentMetadata, question_id: String(params.id) })),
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
  const toggle = await screen.findByRole('button', { name: '生成难度与知识点' })
  await waitFor(() => expect(toggle).toBeEnabled())
  await user.click(toggle)
  expect(screen.getByRole('button', { name: '发起分析' })).toBeDisabled()
  await user.selectOptions(screen.getByLabelText('课程范围'), 'hs_required')
  await user.click(screen.getByRole('button', { name: '发起分析' }))
  return user
}
const changed = vi.fn(async () => {})

describe('题目元数据分析面板', () => {
  it('默认折叠且不展示人工复核、确认表单或未校准文案，收起后保留选择的范围', async () => {
    const user = userEvent.setup()
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    const toggle = await screen.findByRole('button', { name: '生成难度与知识点' })
    await waitFor(() => expect(toggle).toBeEnabled())
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByText('暂无知识点与方法')).toBeVisible()
    expect(screen.getByText('暂无三维评估')).toBeVisible()
    expect(screen.queryByRole('region', { name: '人工复核' })).toBeNull()
    expect(screen.queryByRole('region', { name: '元数据历史' })).toBeNull()
    expect(screen.queryByText(/未校准/)).toBeNull()
    expect(screen.queryByText(/本次分析参考/)).toBeNull()

    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    await user.selectOptions(screen.getByLabelText('课程范围'), 'hs_required')
    await user.click(screen.getByRole('button', { name: '收起' }))
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await user.click(toggle)
    expect(screen.getByLabelText('课程范围')).toHaveValue('hs_required')
    expect(creates).toHaveLength(0)
  })

  it('requires explicit scope, posts with version and idempotency key, and cancels active run', async () => {
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    const user = await start()
    expect(await screen.findByText(/任务状态：分析中/)).toBeVisible()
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
    expect(await screen.findByText('任务状态：分析失败')).toBeVisible()
    expect(screen.getByText('停止原因：模型超时')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '生成难度与知识点' }))
    await user.click(screen.getByRole('button', { name: '重新分析' }))
    await waitFor(() => expect(creates).toHaveLength(2))
    expect(creates[0].idempotency_key).not.toBe(creates[1].idempotency_key)
  })

  it('polls to terminal state, displays AI knowledge and 3D difficulty without legacy scores or step refs, then stops polling', { timeout: 10000 }, async () => {
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await start()
    await screen.findByText(/任务状态：分析中/)
    const legacyNames = ['知识跨度', '推理深度', '方法入口', '条件转化', '计算负担', '分类讨论', '表征切换', '陷阱密度']
    const matrixDimensions = [
      { key: 'knowledge', name: '知识综合度', level: 'L2', uncertain: false, score: null, max_score: null, evidence_type: 'source', evidence_ref: 'stem', note: '综合两章' },
      { key: 'computation', name: '运算复杂度', level: 'L1', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:1', note: '常规运算' },
      { key: 'thinking', name: '思维转化度', level: 'L3', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:2', note: '构造辅助函数' },
    ]
    const succeededAssessment = {
      assessment_id: 'a-1', source: 'model', calibration_status: 'uncalibrated',
      difficulty_scheme: 'matrix_v2', difficulty_total_score: null, difficulty_final_score: null,
      difficulty_label: '较难', evidence: null, issues: [],
      knowledge_entries: [
        { stable_id: 'hs.function', name: '函数概念', category: 'knowledge', role: 'core', evidence: [{ type: 'source', ref: 'stem' }] },
        { stable_id: 'hs.method.sub', name: '换元法', category: 'method', role: 'core', evidence: [{ type: 'derived', ref: 'step:1' }] },
      ],
      difficulty_dimensions: matrixDimensions,
    }
    currentRun = { ...baseRun, status: 'succeeded', assessment: succeededAssessment }
    currentMetadata = {
      ...metadata,
      has_metadata: true,
      generated_course_scope: 'hs_required',
      latest_run: { id: 'r-1', status: 'succeeded', course_scope: 'hs_required', created_at: '2026-10-05T00:00:00Z', error_code: null, stop_reason: null },
      dimensions: {
        knowledge: {
          ...dimension, review_status: 'suggested', applicability: 'current', current_source: 'model',
          current_assessment: { ...summaryDefaults, id: 'a-1', source: 'model', calibration_status: 'uncalibrated', difficulty_label: null, difficulty_total_score: null, difficulty_final_score: null, run_id: 'r-1' },
          entries: succeededAssessment.knowledge_entries,
          latest_suggestion: { ...summaryDefaults, id: 'a-1', source: 'model', calibration_status: 'uncalibrated', difficulty_label: null, difficulty_total_score: null, difficulty_final_score: null, run_id: 'r-1' },
        },
        difficulty: {
          ...dimension, review_status: 'suggested', applicability: 'current', current_source: 'model',
          current_assessment: { ...summaryDefaults, id: 'a-1', source: 'model', calibration_status: 'uncalibrated', difficulty_scheme: 'matrix_v2', difficulty_label: '较难', difficulty_total_score: null, difficulty_final_score: null, run_id: 'r-1' },
          latest_suggestion: { ...summaryDefaults, id: 'a-1', source: 'model', calibration_status: 'uncalibrated', difficulty_scheme: 'matrix_v2', difficulty_label: '较难', difficulty_total_score: null, difficulty_final_score: null, run_id: 'r-1' },
          difficulty: { scheme: 'matrix_v2', dimensions: matrixDimensions, total_score: null, final_score: null, label: '较难', uncertain_dimensions: [] },
        },
      },
    }

    expect(await screen.findByText('函数概念', {}, { timeout: 4000 })).toBeVisible()
    expect(screen.getByText('换元法')).toBeVisible()
    expect(screen.getByText('较难')).toBeVisible()
    expect(screen.getAllByText('AI 生成')).toHaveLength(2)
    expect(screen.queryByText(/未校准/)).toBeNull()
    expect(screen.queryByText(/step:1|step:2/)).toBeNull()
    expect(screen.queryByText(/来源证据/)).toBeNull()
    legacyNames.forEach((name) => expect(screen.queryByText(name)).toBeNull())

    const count = reads
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 2150)) })
    expect(reads).toBe(count)
  })

  it('保留人工确认结果且不标记为 AI 生成，旧八维不展示分数且提示暂无三维评估', async () => {
    const confirmed = {
      ...summaryDefaults,
      id: 'current', source: 'manual', calibration_status: 'uncalibrated', difficulty_final_score: 39,
      difficulty_label: '正式难度不应出现', difficulty_total_score: '38.75',
    }
    currentMetadata = {
      ...metadata,
      has_metadata: true,
      dimensions: {
        knowledge: {
          ...dimension, review_status: 'confirmed', applicability: 'current', current_source: 'manual',
          current_assessment: confirmed,
          entries: [{ stable_id: 'hs.sequence', name: '数列通项', role: 'core', category: 'knowledge', sub_question: '2' }],
          latest_suggestion: { ...confirmed, id: 'new' },
        },
        difficulty: { ...dimension, review_status: 'confirmed', applicability: 'current', current_source: 'manual', current_assessment: confirmed, calibration_status: 'uncalibrated' },
      },
    }
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    expect(await screen.findByText('数列通项')).toBeVisible()
    expect(screen.queryByText('AI 生成')).toBeNull()
    expect(screen.queryByText(/未校准/)).toBeNull()
    expect(screen.queryByText('39')).toBeNull()
    expect(screen.queryByText('正式难度不应出现')).toBeNull()
    expect(screen.getByText('暂无三维评估')).toBeVisible()
    expect(creates).toHaveLength(0)
  })

  it('结果已过期时显式提示且不展示过期知识点与难度', async () => {
    currentMetadata = {
      ...metadata,
      has_metadata: true,
      dimensions: {
        knowledge: {
          ...dimension, review_status: 'confirmed', stale: true, applicability: 'stale',
          entries: [{ stable_id: 'hs.old', name: '旧知识点', role: 'core', category: 'knowledge' }],
        },
        difficulty: { ...dimension, stale: true, applicability: 'stale' },
      },
    }
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    expect(await screen.findByText('部分结果已过期，请重新生成。')).toBeVisible()
    expect(screen.queryByText('旧知识点')).toBeNull()
    expect(screen.getByText('暂无知识点与方法')).toBeVisible()
    expect(screen.getByText('暂无三维评估')).toBeVisible()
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
    const toggle = await screen.findByRole('button', { name: '生成难度与知识点' })
    await waitFor(() => expect(toggle).toBeEnabled())
    release?.()
    expect(abortSpy).toHaveBeenCalled()
    abortSpy.mockRestore()
    expect(screen.queryByText(/旧题目错误/)).toBeNull()
    await userEvent.click(toggle)
    expect(screen.getByLabelText('课程范围')).toHaveValue('')
    mounted.unmount()
    const count = reads
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 2100)) })
    expect(reads).toBe(count)
  })

  it('analysis_enabled 明确为 false 时禁用生成按钮，并说明原因', async () => {
    currentMetadata = { ...metadata, analysis_enabled: false }
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    expect(await screen.findByText('暂未开启 AI 分析。')).toBeVisible()
    expect(screen.getByRole('button', { name: '生成难度与知识点' })).toBeDisabled()
    expect(creates).toHaveLength(0)
  })

  it('processingActive 为 true 时禁用生成按钮并提示等待答案与解析生成完成', async () => {
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} processingActive />)
    expect(await screen.findByText('答案与解析生成中，请等待任务结束后再分析。')).toBeVisible()
    expect(screen.getByRole('button', { name: '生成难度与知识点' })).toBeDisabled()
    expect(creates).toHaveLength(0)
  })

  it('缺省 analysis_enabled 时按旧接口兼容，可正常选择范围并发起分析', async () => {
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    await start()
    await waitFor(() => expect(creates).toHaveLength(1))
    expect(creates[0]).toMatchObject({ question_version: 3, course_scope: 'hs_required' })
  })

  it('新三维矩阵难度展示难度标签、三维明细和 AI 生成标识，未知维度显示待定', async () => {
    const matrixAssessment = {
      id: 'm-1', source: 'model', created_at: '2026-12-16T00:00:00Z', question_version: 3,
      input_hash: 'hash-m-1', calibration_status: 'uncalibrated', legacy: false, run_id: 'r-m-1',
      parent_assessment_id: null, difficulty_scheme: 'matrix_v2',
      difficulty_total_score: null, difficulty_final_score: null, difficulty_label: null, issues: null,
    }
    const matrixDimensions = [
      { key: 'knowledge', name: '知识综合度', level: 'L2', uncertain: false, score: null, max_score: null, evidence_type: 'source', evidence_ref: 'stem', note: '综合两章' },
      { key: 'computation', name: '运算复杂度', level: 'L1', uncertain: true, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:1', note: '' },
      { key: 'thinking', name: '思维转化度', level: 'L3', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:2', note: '构造辅助函数' },
    ]
    currentMetadata = {
      ...metadata,
      has_metadata: true,
      dimensions: {
        knowledge: { ...dimension },
        difficulty: {
          ...dimension,
          review_status: 'suggested',
          applicability: 'current',
          current_source: 'model',
          calibration_status: 'uncalibrated',
          current_assessment: matrixAssessment,
          difficulty: {
            scheme: 'matrix_v2',
            dimensions: matrixDimensions,
            total_score: null,
            final_score: null,
            label: null,
            uncertain_dimensions: ['computation'],
          },
        },
      },
    }
    render(<QuestionMetadataPanel question={{ ...question, difficulty_label: '较难', difficulty_score: null }} onQuestionChanged={changed} />)

    const diffSection = await screen.findByText('知识综合度')
    expect(diffSection).toBeVisible()
    expect(screen.getByText('运算复杂度')).toBeVisible()
    expect(screen.getByText('思维转化度')).toBeVisible()
    expect(screen.getAllByText('待定').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText('AI 生成')).toBeVisible()
    expect(screen.queryByText(/八维/)).not.toBeInTheDocument()
  })

  it('课程范围优先回填 generated_course_scope，显式 null 不退回历史，未提供时回退试评且切题隔离', async () => {
    const pilotQuestion: QuestionDto = {
      ...question,
      id: 'q-1',
      pilot_solution: {
        n: 1, batch: 'b1', version: 3, answer: 'A', entry: '', steps: [], verification: '', pitfall: '', recheck: '',
        knowledge: [], methods: [], difficulty: [], score: null, correction: null, review_owner: null, review_reasons: [],
        options_json: null, answer_text: null, solution_text: null, figures: [], assessment_scope: 'hs_required',
      },
    }
    server.use(
      http.get(`${BASE}/questions/:id/metadata`, ({ params }) => {
        const id = String(params.id)
        if (id === 'q-1') {
          return HttpResponse.json({
            ...metadata, question_id: 'q-1', generated_course_scope: 'hs_required_plus_selective',
            latest_run: { id: 'r-hist', status: 'succeeded', course_scope: 'hs_required', created_at: '2026-10-05T00:00:00Z', error_code: null, stop_reason: null },
          })
        }
        if (id === 'q-2') {
          return HttpResponse.json({
            ...metadata, question_id: 'q-2', generated_course_scope: null,
            latest_run: { id: 'r-hist-2', status: 'succeeded', course_scope: 'hs_required', created_at: '2026-10-05T00:00:00Z', error_code: null, stop_reason: null },
          })
        }
        return HttpResponse.json({
          ...metadata, question_id: 'q-3',
          latest_run: { id: 'r-hist-3', status: 'succeeded', course_scope: 'hs_required_plus_selective', created_at: '2026-10-05T00:00:00Z', error_code: null, stop_reason: null },
        })
      }),
      http.get(`${BASE}/questions/:id/metadata-runs/:run`, ({ params }) => HttpResponse.json({
        ...baseRun, run_id: String(params.run), question_id: String(params.id), status: 'succeeded',
        course_scope: String(params.id) === 'q-3' ? 'hs_required_plus_selective' : 'hs_required',
      })),
    )

    const mounted = render(<QuestionMetadataPanel question={pilotQuestion} onQuestionChanged={changed} />)
    const toggle = await screen.findByRole('button', { name: '生成难度与知识点' })
    await waitFor(() => expect(toggle).toBeEnabled())
    await userEvent.click(toggle)
    await waitFor(() => expect(screen.getByLabelText('课程范围')).toHaveValue('hs_required_plus_selective'))

    await userEvent.selectOptions(screen.getByLabelText('课程范围'), 'hs_required')
    expect(screen.getByLabelText('课程范围')).toHaveValue('hs_required')

    mounted.rerender(<QuestionMetadataPanel question={{ ...pilotQuestion, id: 'q-2' }} onQuestionChanged={changed} />)
    const toggle2 = await screen.findByRole('button', { name: '生成难度与知识点' })
    await waitFor(() => expect(toggle2).toBeEnabled())
    await userEvent.click(toggle2)
    await waitFor(() => expect(screen.getByLabelText('课程范围')).toHaveValue(''))

    mounted.rerender(<QuestionMetadataPanel question={{ ...pilotQuestion, id: 'q-3' }} onQuestionChanged={changed} />)
    const toggle3 = await screen.findByRole('button', { name: '生成难度与知识点' })
    await waitFor(() => expect(toggle3).toBeEnabled())
    await userEvent.click(toggle3)
    await waitFor(() => expect(screen.getByLabelText('课程范围')).toHaveValue('hs_required'))
  })

  it('直接展示中文知识点及解题方法并保留 AI 生成来源标识', async () => {
    currentMetadata = {
      ...metadata,
      has_metadata: true,
      dimensions: {
        knowledge: {
          ...dimension, review_status: 'suggested', applicability: 'current', current_source: 'model',
          current_assessment: { ...summaryDefaults, id: 'a-ai', source: 'model', calibration_status: null, difficulty_label: null, difficulty_total_score: null, difficulty_final_score: null, run_id: 'r-new' },
          entries: [{ stable_id: 'hs.set_logic.set.membership', name: '元素与集合的关系', role: 'core', category: 'knowledge', sub_question: '1' }],
          methods: [{ stable_id: 'hs.methods.substitution', name: '换元法', sub_question: '1', evidence_refs: ['stem'] }],
        },
        difficulty: { ...dimension },
      },
    }
    render(<QuestionMetadataPanel question={question} onQuestionChanged={changed} />)
    expect(await screen.findByRole('button', { name: '重新生成难度与知识点' })).toBeVisible()
    const aside = screen.getByRole('complementary', { name: '知识与难度' })
    expect(within(aside).getByText('元素与集合的关系')).toBeVisible()
    expect(within(aside).getByText('换元法（小问 1）')).toBeVisible()
    expect(within(aside).getByText('AI 生成')).toBeVisible()
  })
})
