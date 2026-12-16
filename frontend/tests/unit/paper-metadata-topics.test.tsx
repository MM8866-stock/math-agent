import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { PaperReader } from '@/features/papers/PaperReader'
import type { ReaderRow } from '@/features/papers/PaperReaderTypes'
import type {
  MetadataDimensionView,
  MetadataRunDto,
  QuestionDto,
  QuestionMetadataDto,
} from '@/lib/api'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const PAPER_ID = '11111111-1111-1111-1111-111111111111'

const baseDimension: MetadataDimensionView = {
  review_status: 'none',
  applicability: 'none',
  current_assessment: null,
  current_source: null,
  legacy: false,
  calibration_status: null,
  stale: false,
  latest_suggestion: null,
  latest_decision: null,
}

function makeRow(questionId: string, order = 1): ReaderRow {
  return {
    question_id: questionId,
    question_number: order,
    source_order: order,
    question_no: String(order),
    has_zjw_annotated_source: false,
    solution_source_id: null,
    question_type: 'subjective',
    stem_text: '已知集合 A={1,2}，求元素关系。',
    quality_status: 'active',
    candidate_id: null,
    candidate_status: null,
    duplicate_of_question_id: null,
  }
}

function makeQuestion(id: string, overrides: Partial<QuestionDto> = {}): QuestionDto {
  return {
    id,
    question_number: 1,
    question_type: 'subjective',
    stem_text: '已知集合 A={1,2}，求元素关系。',
    quality_status: 'active',
    subject: 'math',
    stage: 'high_school',
    grade: 'grade_10',
    difficulty_score: null,
    difficulty_label: null,
    paper_count: 1,
    version: 1,
    created_at: '2026-12-16T00:00:00Z',
    updated_at: '2026-12-16T00:00:00Z',
    options_json: null,
    answer_text: null,
    analysis_text: null,
    solution_text: null,
    key_point_text: null,
    figures: [],
    content_provenance: null,
    pilot_solution: null,
    ...overrides,
  }
}

function renderReader(items: ReaderRow[]) {
  window.history.replaceState(null, '', `/papers/${PAPER_ID}`)
  return render(
    <PaperReader
      items={items}
      paperId={PAPER_ID}
      paperTitle="2026年高一期末"
    />,
  )
}

describe('试卷阅读页知识点与解题方法展示', () => {
  it('已确认知识点与方法不被未确认新建议串用，且保留生成难度与知识点按钮', async () => {
    const metadata: QuestionMetadataDto = {
      question_id: 'q-confirmed',
      version: 1,
      has_metadata: true,
      legacy: false,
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
          ...baseDimension,
          review_status: 'confirmed',
          applicability: 'current',
          current_assessment: {
            id: 'a-confirmed',
            source: 'manual',
            created_at: '2026-12-15T00:00:00Z',
            question_version: 1,
            input_hash: 'h-1',
            calibration_status: null,
            legacy: false,
            run_id: 'r-old',
            parent_assessment_id: null,
            difficulty_total_score: null,
            difficulty_final_score: null,
            difficulty_label: null,
            issues: null,
          },
          entries: [
            {
              stable_id: 'hs.set_logic.set.membership',
              name: '元素与集合的关系',
              category: 'knowledge',
              role: 'core',
              evidence: [{ type: 'source', ref: 'stem' }],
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
            created_at: '2026-12-16T00:00:00Z',
            question_version: 1,
            input_hash: 'h-2',
            calibration_status: 'uncalibrated',
            legacy: false,
            run_id: 'r-new',
            parent_assessment_id: null,
            difficulty_total_score: null,
            difficulty_final_score: null,
            difficulty_label: null,
            issues: null,
          },
        },
        difficulty: { ...baseDimension },
      },
      assessment_history: [],
      decision_history: [],
    }

    const newRun: MetadataRunDto = {
      run_id: 'r-new',
      question_id: 'q-confirmed',
      status: 'succeeded',
      course_scope: 'hs_required',
      question_version: 1,
      error_code: null,
      error_message: null,
      stop_reason: null,
      budget: { max_calls: 4, used_calls: 1, remaining_calls: 3 },
      assessment: {
        assessment_id: 'a-new',
        source: 'model',
        calibration_status: 'uncalibrated',
        difficulty_scheme: 'matrix_v2',
        difficulty_total_score: null,
        difficulty_final_score: null,
        difficulty_label: '中等',
        issues: [],
        knowledge_entries: [
          {
            stable_id: 'hs.function.concept',
            name: '函数概念',
            category: 'knowledge',
            role: 'core',
            evidence: [{ type: 'source', ref: 'stem' }],
          },
        ],
        evidence: {
          methods: [
            {
              stable_id: 'hs.methods.undetermined_coefficient',
              name: '待定系数法',
              sub_question: '2',
              evidence_refs: ['stem'],
            },
          ],
        },
        difficulty_dimensions: [],
      },
    }

    server.use(
      http.get(`${BASE}/questions/:id`, ({ params }) =>
        HttpResponse.json(makeQuestion(String(params.id))),
      ),
      http.get(`${BASE}/questions/:id/processing`, () => HttpResponse.json({
        question_id: 'q-confirmed',
        version: 1,
        status: 'none',
        input_hash: '',
        run: null,
        preview_run: null,
      })),
      http.get(`${BASE}/questions/:id/metadata`, () => HttpResponse.json(metadata)),
      http.get(`${BASE}/questions/:id/metadata-runs/:runId`, () => HttpResponse.json(newRun)),
    )

    renderReader([makeRow('q-confirmed')])

    const aside = await screen.findByRole('complementary', { name: '知识与难度' })
    expect(await within(aside).findByText('元素与集合的关系')).toBeVisible()
    expect(await within(aside).findByText(/换元法/)).toBeVisible()
    expect(within(aside).queryByText('函数概念')).toBeNull()
    expect(within(aside).queryByText('待定系数法')).toBeNull()
    expect(within(aside).getByRole('button', { name: /生成难度与知识点/ })).toBeVisible()
  })

  it('未确认时一起展示新建议的中文知识点与解题方法', async () => {
    const metadata: QuestionMetadataDto = {
      question_id: 'q-suggested',
      version: 1,
      has_metadata: true,
      legacy: false,
      latest_run: {
        id: 'r-sug',
        status: 'succeeded',
        course_scope: 'hs_required',
        created_at: '2026-12-16T00:00:00Z',
        error_code: null,
        stop_reason: null,
      },
      dimensions: {
        knowledge: {
          ...baseDimension,
          review_status: 'suggested',
          applicability: 'none',
          latest_suggestion: {
            id: 'a-sug',
            source: 'model',
            created_at: '2026-12-16T00:00:00Z',
            question_version: 1,
            input_hash: 'h-sug',
            calibration_status: 'uncalibrated',
            legacy: false,
            run_id: 'r-sug',
            parent_assessment_id: null,
            difficulty_total_score: null,
            difficulty_final_score: null,
            difficulty_label: null,
            issues: null,
          },
        },
        difficulty: { ...baseDimension },
      },
      assessment_history: [],
      decision_history: [],
    }

    const sugRun: MetadataRunDto = {
      run_id: 'r-sug',
      question_id: 'q-suggested',
      status: 'succeeded',
      course_scope: 'hs_required',
      question_version: 1,
      error_code: null,
      error_message: null,
      stop_reason: null,
      budget: { max_calls: 4, used_calls: 1, remaining_calls: 3 },
      assessment: {
        assessment_id: 'a-sug',
        source: 'model',
        calibration_status: 'uncalibrated',
        difficulty_scheme: 'matrix_v2',
        difficulty_total_score: null,
        difficulty_final_score: null,
        difficulty_label: '中等',
        issues: [],
        knowledge_entries: [
          {
            stable_id: 'hs.function.concept',
            name: '函数概念',
            category: 'knowledge',
            role: 'core',
            evidence: [{ type: 'source', ref: 'stem' }],
          },
        ],
        evidence: {
          methods: [
            {
              stable_id: 'hs.methods.undetermined_coefficient',
              name: '待定系数法',
              sub_question: null,
              evidence_refs: ['stem'],
            },
          ],
        },
        difficulty_dimensions: [],
      },
    }

    server.use(
      http.get(`${BASE}/questions/:id`, ({ params }) =>
        HttpResponse.json(makeQuestion(String(params.id))),
      ),
      http.get(`${BASE}/questions/:id/processing`, () => HttpResponse.json({
        question_id: 'q-suggested',
        version: 1,
        status: 'none',
        input_hash: '',
        run: null,
        preview_run: null,
      })),
      http.get(`${BASE}/questions/:id/metadata`, () => HttpResponse.json(metadata)),
      http.get(`${BASE}/questions/:id/metadata-runs/:runId`, () => HttpResponse.json(sugRun)),
    )

    renderReader([makeRow('q-suggested')])

    const aside = await screen.findByRole('complementary', { name: '知识与难度' })
    expect(await within(aside).findByText('函数概念')).toBeVisible()
    expect(await within(aside).findByText('待定系数法')).toBeVisible()
    expect(within(aside).getByRole('button', { name: /生成难度与知识点/ })).toBeVisible()
  })

  it('旧评估 entries 和 methods 同为 null 时保留历史试评，显式空数组则清空', async () => {
    const pilot: NonNullable<ReaderRow['pilot_solution']> = {
      n: 1,
      batch: 'b1',
      version: 1,
      answer: 'A',
      entry: '',
      steps: [],
      verification: '',
      pitfall: '',
      recheck: '',
      knowledge: [{ name: '试评知识点', note: '', role: 'core' }],
      methods: [{ name: '试评方法', note: '' }],
      difficulty: [],
      score: null,
      correction: null,
      review_owner: null,
      review_reasons: [],
      options_json: null,
      answer_text: null,
      solution_text: null,
      figures: [],
    }
    const baseConfirmed: QuestionMetadataDto = {
      question_id: 'q-null-topics',
      version: 1,
      has_metadata: true,
      legacy: false,
      latest_run: null,
      dimensions: {
        knowledge: {
          ...baseDimension,
          review_status: 'confirmed',
          applicability: 'current',
          current_assessment: {
            id: 'a-1',
            source: 'legacy',
            created_at: '2026-12-15T00:00:00Z',
            question_version: 1,
            input_hash: 'h-1',
            calibration_status: null,
            legacy: false,
            run_id: null,
            parent_assessment_id: null,
            difficulty_total_score: null,
            difficulty_final_score: null,
            difficulty_label: null,
            issues: null,
          },
          entries: null,
          methods: null,
        },
        difficulty: { ...baseDimension },
      },
      assessment_history: [],
      decision_history: [],
    }

    server.use(
      http.get(`${BASE}/questions/:id`, ({ params }) =>
        HttpResponse.json(makeQuestion(String(params.id), { pilot_solution: pilot })),
      ),
      http.get(`${BASE}/questions/:id/processing`, ({ params }) => HttpResponse.json({
        question_id: String(params.id),
        version: 1,
        status: 'none',
        input_hash: '',
        run: null,
        preview_run: null,
      })),
      http.get(`${BASE}/questions/:id/metadata`, ({ params }) => {
        const id = String(params.id)
        if (id === 'q-empty-topics') {
          return HttpResponse.json({
            ...baseConfirmed,
            question_id: id,
            dimensions: {
              ...baseConfirmed.dimensions,
              knowledge: {
                ...baseConfirmed.dimensions.knowledge,
                entries: [],
                methods: [],
              },
            },
          })
        }
        return HttpResponse.json({ ...baseConfirmed, question_id: id })
      }),
    )

    const user = userEvent.setup()
    renderReader([makeRow('q-null-topics', 1), makeRow('q-empty-topics', 2)])
    const asideNull = await screen.findByRole('complementary', { name: '知识与难度' })
    expect(await within(asideNull).findByText('试评知识点')).toBeVisible()
    expect(await within(asideNull).findByText('试评方法')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    const asideEmpty = await screen.findByRole('complementary', { name: '知识与难度' })
    expect(await within(asideEmpty).findByText('暂无知识点与方法')).toBeVisible()
    expect(within(asideEmpty).queryByText('试评知识点')).toBeNull()
    expect(within(asideEmpty).queryByText('试评方法')).toBeNull()
  })
})
