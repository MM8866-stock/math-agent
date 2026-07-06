/**
 * Review flow integration test.
 * Uses MSW to mock backend API responses.
 *
 * Scenarios covered:
 * 1. Draft list loads with low-confidence drafts first
 * 2. Select a draft and see its detail
 * 3. Edit stem_text and save (PATCH with version)
 * 4. Version conflict handling (409)
 * 5. LLM suggestions display
 * 6. Delete draft
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import {
  listDrafts,
  getDraftDetail,
  patchDraft,
  deleteDraft,
} from '@/lib/api'
import ReviewPage from '@/app/review/page'
import { server } from '../msw/server'

const BASE = 'http://127.0.0.1:8000/api/v1'

vi.mock('next/navigation', () => ({
  useSearchParams: () => new URLSearchParams('file_id=00000000-0000-0000-0000-000000000001'),
}))

describe('Review flow integration', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  // --- Scenario 1: Draft list loads sorted by confidence ---
  it('draft list returns items that can be sorted by confidence ascending', async () => {
    const result = await listDrafts('file-001', { page_size: 100 })
    expect(result.total).toBe(3)

    // Sort by confidence ascending (as the review page does)
    const sorted = [...result.items].sort(
      (a, b) => (a.confidence ?? 1) - (b.confidence ?? 1),
    )
    // Lowest confidence first: draft-002 (0.55), draft-003 (0.78), draft-001 (0.92)
    expect(sorted[0].draft_id).toBe('draft-002')
    expect(sorted[1].draft_id).toBe('draft-003')
    expect(sorted[2].draft_id).toBe('draft-001')
  })

  // --- Scenario 2: Select draft detail ---
  it('getDraftDetail returns full detail with options and answer', async () => {
    const detail = await getDraftDetail('draft-001')
    expect(detail.draft_id).toBe('draft-001')
    expect(detail.stem_text).toContain('集合')
    expect(detail.options_json).toBeDefined()
    expect(detail.options_json!['A']).toBe('{2,3}')
    expect(detail.answer_text).toBe('A')
    expect(detail.solution_text).toContain('A \\cap B')
    expect(detail.binding_score).toBe(0.92)
  })

  // --- Scenario 3: Edit and save ---
  it('patchDraft sends version and returns incremented version', async () => {
    const result = await patchDraft('draft-001', {
      version: 1,
      stem_text: 'Modified stem text',
      answer_text: 'B',
    })
    expect(result.version).toBe(2)
    expect(result.review_status).toBe('corrected')
  })

  // --- Scenario 4: Version conflict ---
  it('patchDraft handles 409 version conflict', async () => {
    // Override handler to return 409
    server.use(
      http.patch(`${BASE}/question-drafts/:draftId`, () => {
        return HttpResponse.json(
          {
            error: {
              code: 'VERSION_CONFLICT',
              message: 'Draft version conflict, current version is 3',
            },
          },
          { status: 409 },
        )
      }),
    )

    await expect(
      patchDraft('draft-001', { version: 1, stem_text: 'old version edit' }),
    ).rejects.toThrow()
  })

  // --- Scenario 5: LLM suggestions display ---
  it('getDraftDetail returns llm_suggestions when present', async () => {
    server.use(
      http.get(`${BASE}/question-drafts/:draftId`, () => {
        return HttpResponse.json({
          draft_id: 'draft-001',
          file_id: 'file-001',
          question_no: 1,
          stem_text: 'Original stem',
          question_type: 'choice',
          confidence: 0.55,
          binding_status: 'low_confidence',
          need_llm_correction: true,
          llm_status: 'completed',
          review_status: 'pending',
          version: 1,
          created_at: '2024-01-01T00:00:00Z',
          updated_at: '2024-01-01T00:00:00Z',
          options_json: { A: 'option A', B: 'option B' },
          answer_text: 'A',
          solution_text: null,
          binding_score: 0.55,
          binding_detail: {},
          llm_suggestions: {
            answer_text: 'B',
            solution_text: 'The correct answer is B because...',
          },
          human_edited_fields: [],
          figures: [],
          formulas: [],
          source_pages: [],
          source_bbox: null,
          raw_markdown: '',
          review_comment: null,
        })
      }),
    )

    const detail = await getDraftDetail('draft-001')
    expect(detail.llm_suggestions).toBeDefined()
    expect(detail.llm_suggestions!['answer_text']).toBe('B')
    expect(detail.llm_suggestions!['solution_text']).toContain('correct answer')
  })

  // --- Scenario 6: Delete draft ---
  it('deleteDraft removes the draft', async () => {
    await expect(deleteDraft('draft-001')).resolves.not.toThrow()
  })

  // --- Scenario 7: Handle draft not found ---
  it('getDraftDetail returns 404 for non-existent draft', async () => {
    server.use(
      http.get(`${BASE}/question-drafts/:draftId`, () => {
        return new HttpResponse(null, { status: 404 })
      }),
    )

    await expect(getDraftDetail('non-existent')).rejects.toThrow()
  })

  // --- Scenario 8: ZJW source drawer ---
  it('opens ZJW source drawer from draft binding_detail.source_question_id', async () => {
    const user = userEvent.setup()
    render(<ReviewPage />)

    await user.click(await screen.findByTestId('draft-card-draft-002'))
    await user.click(await screen.findByRole('button', { name: '查看组卷网来源' }))

    expect(await screen.findByTestId('zjw-source-drawer')).toBeInTheDocument()
    expect(screen.getByText('组卷网来源')).toBeInTheDocument()
    expect(screen.getByText('单题预览')).toBeInTheDocument()
    expect(screen.queryByTestId('source-trace-panel')).not.toBeInTheDocument()
  })

  it('updates an existing question from a ZJW refresh draft', async () => {
    const user = userEvent.setup()
    const targetQuestionId = '00000000-0000-0000-0000-000000000999'
    let publishPayload: Record<string, unknown> | null = null

    server.use(
      http.get(`${BASE}/questions/:questionId`, ({ params }) => {
        if (params.questionId !== targetQuestionId) return new HttpResponse(null, { status: 404 })
        return HttpResponse.json({
          question_id: targetQuestionId,
          question_type: 'fill_blank',
          stem_text: '旧题干',
          answer_text: '旧答案',
          options_json: null,
          source_file_id: 'file-001',
          subject: 'math',
          stage: 'high_school',
          grade: '10',
          license_type: 'cc-by-4.0',
          primary_topic_id: null,
          knowledge_points: [],
          difficulty: 1,
          difficulty_score: 80,
          difficulty_label: '基础',
          metadata_status: 'confirmed',
          content_status: 'published',
          version: 7,
          created_at: '2024-01-01T00:00:00Z',
          solution_text: null,
          source_draft_id: 'draft-old',
          source_pages: [],
          source_bbox: null,
          figures: [],
          formulas: [],
          quality_status: 'published',
          created_by: null,
          approved_by: null,
          approved_at: null,
          updated_at: '2024-01-02T00:00:00Z',
          difficulty_meta: null,
          difficulty_rubric_id: null,
          classification_status: 'confirmed',
          classification_confidence: 0.9,
        })
      }),
      http.post(`${BASE}/question-drafts/:draftId/publish-to-question`, async ({ params, request }) => {
        publishPayload = {
          draft_id: params.draftId,
          ...((await request.json()) as Record<string, unknown>),
        }
        return HttpResponse.json({
          question_id: targetQuestionId,
          draft_id: params.draftId,
          quality_status: 'published',
        })
      }),
    )

    render(<ReviewPage />)

    await user.click(await screen.findByTestId('draft-card-draft-002'))
    await user.type(await screen.findByPlaceholderText('正式题 ID'), targetQuestionId)
    await user.click(screen.getByRole('button', { name: '更新已有题' }))

    expect(await screen.findByText('点击左侧草稿查看详细内容')).toBeInTheDocument()
    expect(publishPayload).toMatchObject({
      draft_id: 'draft-002',
      question_id: targetQuestionId,
      version: 7,
      mode: 'normal',
    })
  })
})
