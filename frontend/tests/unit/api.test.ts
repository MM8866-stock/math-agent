import { describe, it, expect } from 'vitest'
import {
  uploadFile,
  getFileInfo,
  getTaskStatus,
  listDrafts,
  getDraftDetail,
  getDraftSource,
  patchDraft,
  publishDraft,
  publishDraftToQuestion,
  batchPublishDrafts,
  deleteDraft,
  searchQuestions,
  getQuestionDetail,
  getQuestionZjwSourceHistory,
  getFilePages,
  retryFile,
  llmCorrectDraft,
  splitDraft,
  mergeDraft,
  getZjwPaperDetail,
  getZjwSourceQuestion,
  retryZjwQuestion,
  retryZjwPaper,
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

  it('getFilePages returns page image and OCR asset URLs', async () => {
    const result = await getFilePages('file-001')
    expect(result.file_id).toBe('file-001')
    expect(result.pages[0].page_no).toBe(1)
    expect(result.pages[0].page_image_url).toContain('page_1.png')
  })

  it('retryFile starts a retry task', async () => {
    const result = await retryFile('file-001', { retry_from: 'parsing', page_range: [1] })
    expect(result.task_id).toBe('task-retry-001')
    expect(result.parse_status).toBe('parsing')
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

  it('getDraftSource returns source pages and linked OCR blocks', async () => {
    const source = await getDraftSource('draft-001')
    expect(source.filename).toBe('test.pdf')
    expect(source.pages[0].page_no).toBe(1)
    expect(source.pages[0].blocks[0].linked).toBe(true)
    expect(source.pages[0].blocks[0].markdown_text).toContain('已知集合')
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

  it('llmCorrectDraft starts manual LLM correction', async () => {
    const result = await llmCorrectDraft('draft-001')
    expect(result.task_id).toBe('task-llm-001')
    expect(result.llm_status).toBe('correcting')
  })

  it('splitDraft and mergeDraft return new draft metadata', async () => {
    const split = await splitDraft('draft-001', { split_after_line: 12 })
    expect(split.original_status).toBe('split')
    expect(split.new_drafts).toHaveLength(2)

    const merged = await mergeDraft('draft-001-a', { target_draft_id: 'draft-001-b' })
    expect(merged.new_draft.draft_id).toBe('draft-merged-new')
  })

  // --- Publish ---

  it('publishDraft publishes a single draft', async () => {
    const result = await publishDraft('draft-001', { subject: 'math' })
    expect(result.question_id).toBe('q-001')
    expect(result.draft_id).toBe('draft-001')
  })

  it('publishDraftToQuestion updates an existing question', async () => {
    const result = await publishDraftToQuestion('draft-002', {
      question_id: 'q-001',
      version: 3,
      mode: 'normal',
    })
    expect(result.question_id).toBe('q-001')
    expect(result.draft_id).toBe('draft-002')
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

  it('getQuestionZjwSourceHistory returns historical ZJW links by question id', async () => {
    const history = await getQuestionZjwSourceHistory('q-001')
    expect(history.question_id).toBe('q-001')
    expect(history.items.map((item) => item.source_version)).toEqual([1, 2])
    expect(history.items[1].is_current_source).toBe(true)
    expect(history.items[1].render_id).toBe('render-v2')
  })

  // --- ZJW source trace ---

  it('getZjwSourceQuestion returns source question detail and split state', async () => {
    const detail = await getZjwSourceQuestion('source-question-001')
    expect(detail.source_question_id).toBe('source-question-001')
    expect(detail.paper.paper_id).toBe('paper-001')
    expect(detail.metadata.difficulty_hint).toBe('基础')
    expect(detail.metadata.is_current).toBe(false)
    expect(detail.preview.preview_png_url).toContain('/zjw/assets/questions/')
    expect(detail.split?.split_strategy).toBe('rule')
    expect(detail.task?.processing_task_id).toBe('task-001')
  })

  it('getZjwPaperDetail returns failed question list', async () => {
    const detail = await getZjwPaperDetail('paper-001')
    expect(detail.paper.paper_id).toBe('paper-001')
    expect(detail.failed_questions).toHaveLength(1)
    expect(detail.failed_questions[0].source_question_id).toBe('source-question-012')
    expect(detail.failed_questions[0].error_code).toBe('ZJW_DRAFT_EMPTY_SLICE')
    expect(detail.failed_questions[0].source_url).toContain('#q12')
  })

  it('retryZjwQuestion starts a question-level retry without refresh payload', async () => {
    const result = await retryZjwQuestion('source-question-001', { retry_from: 'classify' })
    expect(result.ok).toBe(true)
    expect(result.retry_from).toBe('classify')
    expect(result.source_question_id).toBe('source-question-001')
    expect(result.task_id).toBe('task-zjw-question-retry')
  })

  it('retryZjwPaper starts a paper-level retry', async () => {
    const result = await retryZjwPaper('paper-001', { retry_from: 'split' })
    expect(result.ok).toBe(true)
    expect(result.retry_from).toBe('split')
    expect(result.paper_id).toBe('paper-001')
    expect(result.task_id).toBe('task-zjw-paper-retry')
  })
})
