// 模块职责：前端自动化测试（frontend/tests/unit/question-metadata-review.test.tsx）。
// 覆盖人工复核的分别确认、修正（理由必填、证据 type/ref）、跳过、409 不自动覆盖、
// stale／取消禁止应用与未校准提示不可消除。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { MetadataReviewForm } from '@/features/questions/MetadataReviewForm'
import type { MetadataAssessmentDto, QuestionMetadataDto } from '@/lib/api/question-metadata'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const QID = 'q-1'

const suggestion = {
  id: 'assessment-1', source: 'model', created_at: '2026-10-05T00:00:00Z', question_version: 1,
  input_hash: 'hash-1', calibration_status: 'uncalibrated', legacy: false, run_id: 'run-1',
  parent_assessment_id: null, difficulty_total_score: '12', difficulty_final_score: 12,
  difficulty_label: null, issues: null,
}

function dimensionScore(overrides: Record<string, unknown> = {}) {
  return {
    key: 'logic', name: '逻辑推理', level: 'L2', uncertain: false, score: '2', max_score: '5',
    evidence_type: 'source', evidence_ref: 'step-1', note: null, ...overrides,
  }
}

function metadataView(overrides: { version?: number; knowledge?: Record<string, unknown>; difficulty?: Record<string, unknown> } = {}): QuestionMetadataDto {
  return {
    question_id: QID,
    version: overrides.version ?? 2,
    has_metadata: true,
    legacy: false,
    dimensions: {
      knowledge: {
        review_status: 'suggested', applicability: 'current', current_assessment: null,
        current_source: null, legacy: false, calibration_status: null, stale: false,
        latest_suggestion: suggestion, latest_decision: null,
        entries: [{ stable_id: 'HS-ALG-001', category: 'algebra', role: 'core', sub_question: null, evidence: [{ type: 'source', ref: 'step-1' }] }],
        ...overrides.knowledge,
      },
      difficulty: {
        review_status: 'suggested', applicability: 'current', current_assessment: null,
        current_source: null, legacy: false, calibration_status: 'uncalibrated', stale: false,
        latest_suggestion: suggestion, latest_decision: null,
        difficulty: {
          dimensions: [dimensionScore(), dimensionScore({ key: 'calc', name: '运算求解', level: null, uncertain: true, score: null })],
          total_score: '12', final_score: 12, label: null, uncertain_dimensions: ['calc'],
        },
        ...overrides.difficulty,
      },
    },
    latest_run: { id: 'run-1', status: 'succeeded', course_scope: 'hs_required', created_at: '2026-10-05T00:00:00Z', error_code: null, stop_reason: null },
  }
}

const assessment: MetadataAssessmentDto = {
  assessment_id: 'assessment-1', source: 'model', calibration_status: 'uncalibrated',
  difficulty_total_score: '12', difficulty_final_score: 12, difficulty_label: null,
  knowledge_entries: [{ stable_id: 'HS-ALG-001', category: 'algebra', role: 'core', sub_question: null, evidence: [{ type: 'source', ref: 'step-1' }] }],
  difficulty_dimensions: [dimensionScore()], issues: null, evidence: null,
}

function renderForm(view: QuestionMetadataDto, options: { runStatus?: string | null } = {}) {
  const onApplied = vi.fn().mockResolvedValue(undefined)
  render(<MetadataReviewForm questionId={QID} view={view} assessment={assessment} runStatus={options.runStatus ?? 'succeeded'} onApplied={onApplied} />)
  return { onApplied }
}

function mockMetadata(view: QuestionMetadataDto, onGet?: () => void) {
  server.use(http.get(`${BASE}/questions/${QID}/metadata`, () => {
    onGet?.()
    return HttpResponse.json(view)
  }))
}

function captureDecisions() {
  const bodies: Array<{ question_version: number; decisions: Array<Record<string, unknown>> }> = []
  server.use(http.post(`${BASE}/questions/${QID}/metadata-decisions`, async ({ request }) => {
    bodies.push(await request.json() as { question_version: number; decisions: Array<Record<string, unknown>> })
    return HttpResponse.json(metadataView())
  }))
  return bodies
}

afterEach(() => server.resetHandlers())

describe('MetadataReviewForm', () => {
  it('只显示和提交仍待复核的维度', async () => {
    const view = metadataView({ knowledge: { review_status: 'confirmed', current_assessment: suggestion } })
    mockMetadata(view)
    const bodies = captureDecisions()
    renderForm(view)
    expect(screen.queryByRole('group', { name: '知识点' })).toBeNull()
    expect(screen.getByRole('group', { name: '难度' })).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: '应用人工复核' }))
    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0].decisions.map((d) => d.dimension)).toEqual(['difficulty'])
  })

  it('没有待确认建议时不显示复核表单，已跳过的评估不会重复出现', () => {
    renderForm(metadataView({ knowledge: { latest_suggestion: null },
      difficulty: { review_status: 'skipped', latest_decision: { assessment_id: suggestion.id } },
    }))
    expect(screen.queryByRole('region', { name: '人工复核' })).toBeNull()
  })

  it('分别确认知识点与难度，并使用刷新后的最新 question.version', async () => {
    mockMetadata(metadataView({ version: 3 }))
    const bodies = captureDecisions()
    renderForm(metadataView({ version: 1 }))

    await userEvent.click(screen.getByRole('button', { name: '应用人工复核' }))

    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0].question_version).toBe(3)
    expect(bodies[0].decisions).toHaveLength(2)
    expect(bodies[0].decisions.map((item) => [item.dimension, item.action, item.assessment_id])).toEqual([
      ['knowledge', 'confirm', 'assessment-1'],
      ['difficulty', 'confirm', 'assessment-1'],
    ])
    expect(screen.getByRole('status')).toHaveTextContent('已应用')
  })

  it('修正知识点要求理由，证据使用 [{type, ref}] 并可选择目录条目', async () => {
    mockMetadata(metadataView())
    const bodies = captureDecisions()
    server.use(
      http.get(`${BASE}/metadata/taxonomies/current`, () => HttpResponse.json({
        version_id: 'tax-1', version_key: 'v1', title: '高中数学', content_hash: 'c', course_scopes: ['hs_required'], entry_count: 2, status: 'published', published_at: null,
      })),
      http.get(`${BASE}/metadata/taxonomies/tax-1/entries`, () => HttpResponse.json({
        version_id: 'tax-1', version_key: 'v1', page: 1, page_size: 20, total: 1,
        items: [{ stable_id: 'HS-FUNC-002', name: '函数单调性', category: 'function', parent_stable_id: null, course_scope: 'hs_required', aliases: null, description: null }],
      })),
    )
    renderForm(metadataView())

    await userEvent.click(screen.getAllByRole('radio', { name: '修正后应用' })[0])
    await userEvent.click(screen.getByRole('button', { name: '应用人工复核' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('修正知识点必须填写理由。')
    expect(bodies).toHaveLength(0)

    await userEvent.type(screen.getByLabelText('复核理由'), '模型漏掉了函数单调性')
    await userEvent.click(screen.getByRole('button', { name: '搜索目录' }))
    await userEvent.click(await screen.findByRole('button', { name: '选择' }))
    await userEvent.click(screen.getByRole('button', { name: '应用人工复核' }))

    await waitFor(() => expect(bodies).toHaveLength(1))
    const knowledge = bodies[0].decisions[0]
    expect(knowledge.action).toBe('replace')
    expect(knowledge.reason).toBe('模型漏掉了函数单调性')
    expect(knowledge.knowledge_entries).toEqual([
      { stable_id: 'HS-ALG-001', role: 'core', sub_question: null, evidence: [{ type: 'source', ref: 'step-1' }] },
      { stable_id: 'HS-FUNC-002', role: 'core', sub_question: null, evidence: [] },
    ])
    expect(knowledge).not.toHaveProperty('evidence_refs')
  })

  it('修正难度提交八维等级/不确定与证据，且不提交总分', async () => {
    mockMetadata(metadataView())
    const bodies = captureDecisions()
    renderForm(metadataView())

    await userEvent.click(screen.getAllByRole('radio', { name: '修正后应用' })[1])
    await userEvent.selectOptions(screen.getByLabelText('逻辑推理 等级'), 'L3')
    await userEvent.clear(screen.getByLabelText('逻辑推理 证据引用'))
    await userEvent.type(screen.getByLabelText('逻辑推理 证据引用'), 'step-9')
    await userEvent.type(screen.getByLabelText('复核理由'), '按解析重新定级')
    await userEvent.click(screen.getByRole('button', { name: '应用人工复核' }))

    await waitFor(() => expect(bodies).toHaveLength(1))
    const difficulty = bodies[0].decisions[1]
    expect(difficulty.action).toBe('replace')
    expect(difficulty.difficulty_levels).toEqual({
      logic: { level: 'L3', uncertain: false, evidence_type: 'source', evidence_ref: 'step-9', note: '' },
      calc: { level: '', uncertain: true, evidence_type: 'source', evidence_ref: 'step-1', note: '' },
    })
    expect(JSON.stringify(difficulty)).not.toContain('total_score')
    expect(screen.getByText(/总分由后端规则重算，不可编辑/)).toBeInTheDocument()
  })

  it('跳过不需要理由', async () => {
    mockMetadata(metadataView())
    const bodies = captureDecisions()
    renderForm(metadataView())

    await userEvent.click(screen.getAllByRole('radio', { name: '跳过' })[0])
    await userEvent.click(screen.getAllByRole('radio', { name: '跳过' })[1])
    await userEvent.click(screen.getByRole('button', { name: '应用人工复核' }))

    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0].decisions.map((item) => item.action)).toEqual(['skip', 'skip'])
  })

  it('409 提示刷新且不自动覆盖', async () => {
    const getSpy = vi.fn()
    mockMetadata(metadataView(), getSpy)
    server.use(http.post(`${BASE}/questions/${QID}/metadata-decisions`, () => HttpResponse.json(
      { error: { code: 'VERSION_CONFLICT', message: '题目版本冲突' } }, { status: 409 },
    )))
    renderForm(metadataView())

    await userEvent.click(screen.getByRole('button', { name: '应用人工复核' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('未自动覆盖')
    expect(screen.getByRole('button', { name: '刷新最新版本' })).toBeInTheDocument()
    // 提交前读取一次最新版本；冲突后不得自动再读或覆盖。
    expect(getSpy).toHaveBeenCalledTimes(1)
  })

  it('stale 或已取消的运行禁止应用，未校准提示不可消除', async () => {
    mockMetadata(metadataView({ knowledge: { stale: true } }))
    const bodies = captureDecisions()
    renderForm(metadataView({ knowledge: { stale: true } }), { runStatus: 'cancelled' })

    expect(screen.getAllByRole('radio', { name: '确认建议' })[0]).toBeDisabled()
    expect(screen.getAllByText(/禁止应用（可跳过）/)).toHaveLength(2)
    await userEvent.click(screen.getByRole('button', { name: '应用人工复核' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('知识点结果已失效，不能应用。')
    expect(bodies).toHaveLength(0)

    expect(screen.getByText(/该提示不可消除/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /关闭|知道了|忽略/ })).not.toBeInTheDocument()
  })
})
