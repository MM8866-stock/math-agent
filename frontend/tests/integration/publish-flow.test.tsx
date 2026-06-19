/**
 * Publish flow integration test.
 * Uses MSW to mock backend API responses.
 *
 * Scenarios covered:
 * 1. Single publish success
 * 2. Single publish failure (draft not publishable)
 * 3. Batch publish all succeed
 * 4. Batch publish partial failure
 * 5. Search questions after publish
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { http, HttpResponse } from 'msw'
import {
  publishDraft,
  batchPublishDrafts,
  searchQuestions,
} from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://127.0.0.1:8000/api/v1'

describe('Publish flow integration', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  // --- Scenario 1: Single publish success ---
  it('publishDraft creates a formal question', async () => {
    const result = await publishDraft('draft-001', {
      subject: 'math',
      stage: 'high_school',
      grade: '10',
    })
    expect(result.question_id).toBe('q-001')
    expect(result.draft_id).toBe('draft-001')
  })

  // --- Scenario 2: Publish failure - not publishable ---
  it('publishDraft fails when draft stem is empty', async () => {
    server.use(
      http.post(`${BASE}/question-drafts/:draftId/publish`, () => {
        return HttpResponse.json(
          {
            error: {
              code: 'DRAFT_NOT_PUBLISHABLE',
              message: 'stem_text is empty',
            },
          },
          { status: 422 },
        )
      }),
    )

    await expect(
      publishDraft('draft-bad', { subject: 'math' }),
    ).rejects.toThrow()
  })

  // --- Scenario 3: Batch publish all succeed ---
  it('batchPublishDrafts returns all succeeded', async () => {
    const result = await batchPublishDrafts(
      ['draft-001', 'draft-002', 'draft-003'],
      { subject: 'math', stage: 'high_school' },
    )
    expect(result.summary.total).toBe(3)
    expect(result.summary.success_count).toBe(3)
    expect(result.summary.failed_count).toBe(0)
    expect(result.data.succeeded).toHaveLength(3)
    expect(result.data.failed).toHaveLength(0)
  })

  // --- Scenario 4: Batch publish partial failure ---
  it('batchPublishDrafts handles partial failure', async () => {
    server.use(
      http.post(`${BASE}/question-drafts/batch-publish`, async ({ request }) => {
        const body = (await request.json()) as { draft_ids: string[] }
        return HttpResponse.json({
          data: {
            succeeded: [
              { draft_id: body.draft_ids[0], question_id: 'q-new-1' },
            ],
            failed: [
              {
                draft_id: body.draft_ids[1],
                error_code: 'DRAFT_NOT_PUBLISHABLE',
                message: 'stem_text is empty',
              },
              {
                draft_id: body.draft_ids[2],
                error_code: 'DRAFT_NOT_PUBLISHABLE',
                message: 'question_type not determined',
              },
            ],
          },
          summary: {
            total: 3,
            success_count: 1,
            failed_count: 2,
          },
        })
      }),
    )

    const result = await batchPublishDrafts(
      ['draft-001', 'draft-002', 'draft-003'],
      { subject: 'math' },
    )
    expect(result.summary.total).toBe(3)
    expect(result.summary.success_count).toBe(1)
    expect(result.summary.failed_count).toBe(2)
    expect(result.data.succeeded).toHaveLength(1)
    expect(result.data.failed).toHaveLength(2)
    expect(result.data.failed[0].error_code).toBe('DRAFT_NOT_PUBLISHABLE')
  })

  // --- Scenario 5: Search after publish ---
  it('searchQuestions finds published questions', async () => {
    const result = await searchQuestions({ q: '集合', subject: 'math' })
    expect(result.total).toBeGreaterThanOrEqual(1)
    expect(result.items[0].stem_text).toContain('集合')
    expect(result.items[0].subject).toBe('math')
  })

  // --- Scenario 6: Search with filters ---
  it('searchQuestions with question_type filter', async () => {
    const result = await searchQuestions({
      subject: 'math',
      question_type: 'choice',
    })
    expect(result.items[0].question_type).toBe('choice')
  })

  // --- Scenario 7: Batch publish HTTP 200 (not 207) ---
  it('batchPublishDrafts returns HTTP 200 even with partial failures', async () => {
    server.use(
      http.post(`${BASE}/question-drafts/batch-publish`, async ({ request }) => {
        const body = (await request.json()) as { draft_ids: string[] }
        // HTTP 200 with succeeded/failed breakdown (NOT 207)
        return HttpResponse.json({
          data: {
            succeeded: [{ draft_id: body.draft_ids[0], question_id: 'q-1' }],
            failed: [
              {
                draft_id: body.draft_ids[1],
                error_code: 'DRAFT_NOT_PUBLISHABLE',
                message: 'stem_text is empty',
              },
            ],
          },
          summary: { total: 2, success_count: 1, failed_count: 1 },
        })
      }),
    )

    // Should not throw (HTTP 200)
    const result = await batchPublishDrafts(['draft-001', 'draft-002'], {
      subject: 'math',
    })
    expect(result.summary.success_count).toBe(1)
    expect(result.summary.failed_count).toBe(1)
  })
})
