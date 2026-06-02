import { describe, it, expect } from 'vitest'
import {
  uploadFile,
  getFileInfo,
  getTaskStatus,
  listDrafts,
  getDraftDetail,
  patchDraft,
  publishDraft,
  batchPublishDrafts,
  deleteDraft,
  searchQuestions,
  getQuestionDetail,
} from '@/lib/api'

// Tests rely on MSW to mock HTTP responses (configured in tests/setup.ts)

describe('API client', () => {
  // --- Upload ---

  it('uploadFile sends multipart form data and returns file info', async () => {
    const file = new File(['test content'], 'test.pdf', { type: 'application/pdf' })
    const result = await uploadFile(file, { subject: 'math', stage: 'high_school' })
    expect(result.file_id).toBe('file-001')
    expect(result.task_id).toBe('task-001')
    expect(result.parse_status).toBe('uploaded')
    expect(result.polling_url).toContain('/tasks/')
  })

  // --- File info ---

  it('getFileInfo returns file details', async () => {
    const info = await getFileInfo('file-001')
    expect(info.file_id).toBe('file-001')
    expect(info.filename).toBe('test.pdf')
    expect(info.parse_status).toBe('review_pending')
    expect(info.draft_count).toBe(3)
  })

  // --- Task status ---

  it('getTaskStatus returns task progress', async () => {
    const status = await getTaskStatus('task-001')
    expect(status.task_id).toBe('task-001')
    expect(status.status).toBe('running')
    expect(status.progress).toBe(0.5)
  })

  // --- Drafts ---

  it('listDrafts returns paginated draft list', async () => {
    const result = await listDrafts('file-001')
    expect(result.total).toBe(3)
    expect(result.items).toHaveLength(3)
    expect(result.items[0].draft_id).toBe('draft-001')
  })

  it('getDraftDetail returns full draft detail', async () => {
    const detail = await getDraftDetail('draft-001')
    expect(detail.draft_id).toBe('draft-001')
    expect(detail.answer_text).toBe('A')
    expect(detail.options_json).toBeDefined()
    expect(detail.binding_score).toBe(0.92)
  })

  it('patchDraft sends version and returns updated version', async () => {
    const result = await patchDraft('draft-001', {
      version: 1,
      stem_text: 'Updated stem',
    })
    expect(result.draft_id).toBe('draft-001')
    expect(result.version).toBe(2)
    expect(result.review_status).toBe('corrected')
  })

  // --- Publish ---

  it('publishDraft publishes a single draft', async () => {
    const result = await publishDraft('draft-001', { subject: 'math' })
    expect(result.question_id).toBe('q-001')
    expect(result.draft_id).toBe('draft-001')
  })

  it('batchPublishDrafts returns succeeded/failed breakdown', async () => {
    const result = await batchPublishDrafts(['draft-001', 'draft-002'], {
      subject: 'math',
    })
    expect(result.summary.total).toBe(2)
    expect(result.summary.success_count).toBe(2)
    expect(result.summary.failed_count).toBe(0)
    expect(result.data.succeeded).toHaveLength(2)
    expect(result.data.failed).toHaveLength(0)
  })

  // --- Delete ---

  it('deleteDraft completes without error', async () => {
    await expect(deleteDraft('draft-001')).resolves.not.toThrow()
  })

  // --- Search ---

  it('searchQuestions returns paginated results', async () => {
    const result = await searchQuestions({ q: '集合', subject: 'math' })
    expect(result.total).toBe(1)
    expect(result.items).toHaveLength(1)
    expect(result.items[0].question_id).toBe('q-001')
    expect(result.items[0].subject).toBe('math')
  })

  it('getQuestionDetail returns complete question database fields', async () => {
    const detail = await getQuestionDetail('q-001')
    expect(detail.question_id).toBe('q-001')
    expect(detail.options_json!['A']).toBe('{2,3}')
    expect(detail.solution_text).toContain('故选 A')
    expect(detail.source_draft_id).toBe('draft-001')
    expect(detail.quality_status).toBe('published')
    expect(detail.version).toBe(3)
  })
})
