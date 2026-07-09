import { http, HttpResponse } from 'msw'

const BASE = 'http://127.0.0.1:8000/api/v1'

// --- Mock data ---

export const mockDrafts = [
  {
    draft_id: 'draft-001',
    file_id: 'file-001',
    question_no: 1,
    stem_text: '已知集合 $A=\\{1,2,3\\}$，$B=\\{2,3,4\\}$，求 $A \\cap B$。',
    question_type: 'choice',
    confidence: 0.92,
    binding_status: 'success',
    need_llm_correction: false,
    llm_status: 'completed',
    review_status: 'pending',
    version: 1,
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  },
  {
    draft_id: 'draft-002',
    file_id: 'file-001',
    question_no: 2,
    stem_text: '函数 $f(x)=x^2+2x+1$ 的最小值为 ___。',
    question_type: 'fill_blank',
    confidence: 0.55,
    binding_status: 'low_confidence',
    need_llm_correction: true,
    llm_status: 'completed',
    review_status: 'pending',
    version: 1,
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  },
  {
    draft_id: 'draft-003',
    file_id: 'file-001',
    question_no: 3,
    stem_text: '证明：若 $a > b > 0$，则 $a^2 > b^2$。',
    question_type: 'proof',
    confidence: 0.78,
    binding_status: 'success',
    need_llm_correction: false,
    llm_status: 'pending',
    review_status: 'pending',
    version: 1,
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  },
]

export const mockDraftDetail = {
  ...mockDrafts[0],
  raw_markdown: '1. 已知集合 $A=\\{1,2,3\\}$，$B=\\{2,3,4\\}$，求 $A \\cap B$。',
  options_json: { A: '{2,3}', B: '{1,2}', C: '{3,4}', D: '{1,4}' },
  answer_text: 'A',
  solution_text: '$A \\cap B = \\{2,3\\}$，故选 A。',
  source_pages: [{ page_no: 1, bbox: { x0: 0, y0: 0, x1: 500, y1: 200 } }],
  source_bbox: { x0: 0, y0: 0, x1: 500, y1: 200 },
  figures: [],
  formulas: [],
  binding_score: 0.92,
  binding_detail: { text_sim: 0.95, token_overlap: 0.90, order_prox: 0.88, pos_prior: 0.95 },
  llm_suggestions: {},
  human_edited_fields: [],
  review_comment: null,
}

export const mockDraftSource = {
  draft_id: 'draft-001',
  file_id: 'file-001',
  filename: 'test.pdf',
  source_pages: [{ page_no: 1, bbox: { x0: 0, y0: 0, x1: 500, y1: 200 } }],
  source_bbox: { x0: 0, y0: 0, x1: 500, y1: 200 },
  source_block_ids: ['block-001'],
  pages: [
    {
      page_no: 1,
      bbox: { x0: 0, y0: 0, x1: 500, y1: 200 },
      page_image_url: '/api/v1/storage/file-001/mineru_output/pages/page_1.png',
      blocks: [
        {
          block_id: 'block-001',
          source_block_id: 'p1_b1',
          page_no: 1,
          reading_order: 1,
          block_type: 'text',
          text: '已知集合 A，求交集。',
          markdown_text: '已知集合 $A$，求交集。',
          bbox: { x0: 0, y0: 0, x1: 500, y1: 200 },
          asset_url: null,
          linked: true,
        },
        {
          block_id: 'block-002',
          source_block_id: 'p1_b2',
          page_no: 1,
          reading_order: 2,
          block_type: 'text',
          text: '下一题内容。',
          markdown_text: '下一题内容。',
          bbox: null,
          asset_url: null,
          linked: false,
        },
      ],
    },
  ],
}

export const mockZjwSourceQuestionDetail = {
  source_question_id: 'source-question-001',
  paper: {
    paper_id: 'paper-001',
    title: '高一数学集合单元测试',
    url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
    file_id: 'file-001',
    split_run_id: 'split-run-001',
    render_id: 'render-001',
  },
  metadata: {
    source_version: 2,
    is_current: false,
    question_no: '1',
    question_type_source: '单选题',
    question_type_norm: 'choice',
    difficulty_coefficient: 0.85,
    difficulty_hint: '基础',
    knowledge_points: ['集合的交集'],
    quality_flags: ['low_confidence'],
    status: 'draft_created',
    error_code: null,
    error_message: null,
  },
  preview: {
    preview_png_url: '/api/v1/zjw/assets/questions/source-question-001/preview.png',
    preview_html_available: true,
  },
  task: {
    file_id: 'file-001',
    processing_task_id: 'task-001',
    task_status: 'completed',
    current_stage: 'classify',
    target_step: null,
    paper_status: 'draft_created',
    error_code: null,
    error_message: null,
  },
  split: {
    split_run_id: 'split-run-001',
    status: 'succeeded',
    document_type: 'pure_paper',
    split_strategy: 'rule',
    rule_version: 'zjw-paper-rules-v1',
    low_confidence_count: 1,
    question_count_expected: 20,
    question_count_matched: 19,
    error_code: null,
    error_message: null,
  },
  split_evidence: {
    strategy: 'rule',
    rule_version: 'zjw-paper-rules-v1',
    markdown_span: { start: 120, end: 460 },
    page_range: [1],
    block_ids: ['block-001'],
    confidence: 0.74,
    warnings: ['题号附近 OCR 块较弱'],
  },
  links: {
    draft_id: 'draft-001',
    question_id: null,
  },
}

export const mockZjwPaperDetail = {
  paper: {
    paper_id: 'paper-001',
    title: '高一数学集合单元测试',
    url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
    status: 'draft_created',
    document_type: 'pure_paper',
    split_strategy: 'rule',
    source_version: 2,
    question_count: 20,
    draft_count: 19,
    file_id: 'file-001',
    task_id: 'task-001',
    render_id: 'render-001',
    split_run_id: 'split-run-001',
    error_code: null,
    error_message: null,
    updated_at: '2024-01-02T00:00:00Z',
  },
  url_inputs: [],
  renders: [],
  split_runs: [
    {
      split_run_id: 'split-run-001',
      status: 'partial',
      question_count_expected: 20,
      question_count_matched: 20,
    },
  ],
  questions: [],
  failed_questions: [
    {
      source_question_id: 'source-question-012',
      source_order: 12,
      question_no: '12',
      error_code: 'ZJW_DRAFT_EMPTY_SLICE',
      error_message: 'empty markdown slice',
      source_url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html#q12',
    },
  ],
}

export const mockQuestions = [
  {
    question_id: 'q-001',
    question_type: 'choice',
    stem_text: '已知集合 $A=\\{1,2,3\\}$，$B=\\{2,3,4\\}$，求 $A \\cap B$。',
    stem_highlight: null,
    answer_text: 'A',
    options_json: { A: '{2,3}', B: '{1,2}', C: '{3,4}', D: '{1,4}' },
    source_file_id: 'file-001',
    subject: 'math',
    stage: 'high_school',
    grade: '10',
    license_type: 'cc-by-4.0',
    version: 3,
    created_at: '2024-01-01T00:00:00Z',
  },
]

export const mockQuestionDetail = {
  ...mockQuestions[0],
  options_json: { A: '{2,3}', B: '{1,2}', C: '{3,4}', D: '{1,4}' },
  solution_text: '$A \\cap B = \\{2,3\\}$，故选 A。',
  source_draft_id: 'draft-001',
  source_pages: [{ page_no: 1, bbox: { x0: 0, y0: 0, x1: 500, y1: 200 } }],
  source_bbox: { x0: 0, y0: 0, x1: 500, y1: 200 },
  figures: ['figure-001.png'],
  formulas: [{ latex: 'A \\cap B' }],
  quality_status: 'published',
  created_by: null,
  approved_by: null,
  approved_at: null,
  version: 3,
  updated_at: '2024-01-02T00:00:00Z',
}

export const mockQuestionZjwSourceHistory = {
  question_id: 'q-001',
  version: 3,
  source_draft_id: 'draft-refresh',
  items: [
    {
      link_id: 'link-v1',
      source_question_id: 'source-question-v1',
      source_version: 1,
      source_order: 1,
      draft_id: 'draft-001',
      split_run_id: 'split-v1',
      render_id: 'render-v1',
      file_id: 'file-001',
      processing_task_id: 'task-001',
      status: 'published',
      is_current_source: false,
      created_at: '2024-01-01T00:00:00Z',
      updated_at: '2024-01-01T00:01:00Z',
      paper: {
        paper_id: 'paper-001',
        title: '组卷网测试卷 v1',
        url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
      },
      question_no: '1',
      question_type_source: '单选题',
      question_type_norm: 'choice',
      difficulty_hint: '基础',
      quality_flags: [],
      source_question_status: 'published',
      preview_png_url: '/api/v1/zjw/assets/questions/source-question-v1/preview.png',
    },
    {
      link_id: 'link-v2',
      source_question_id: 'source-question-v2',
      source_version: 2,
      source_order: 1,
      draft_id: 'draft-refresh',
      split_run_id: 'split-v2',
      render_id: 'render-v2',
      file_id: 'file-001',
      processing_task_id: 'task-001',
      status: 'published',
      is_current_source: true,
      created_at: '2024-01-02T00:00:00Z',
      updated_at: '2024-01-02T00:01:00Z',
      paper: {
        paper_id: 'paper-001',
        title: '组卷网测试卷 v2',
        url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
      },
      question_no: '1',
      question_type_source: '单选题',
      question_type_norm: 'choice',
      difficulty_hint: '基础',
      quality_flags: [],
      source_question_status: 'published',
      preview_png_url: '/api/v1/zjw/assets/questions/source-question-v2/preview.png',
    },
  ],
}

// --- Default handlers ---

export const handlers = [
  // Upload
  http.post(`${BASE}/files/upload`, async () => {
    return HttpResponse.json({
      file_id: 'file-001',
      task_id: 'task-001',
      parse_status: 'uploaded',
      polling_url: '/api/v1/tasks/task-001',
    })
  }),

  // Task status
  http.get(`${BASE}/tasks/:taskId`, () => {
    return HttpResponse.json({
      task_id: 'task-001',
      stage: 'normalizing',
      progress: 0.5,
      status: 'running',
    })
  }),

  // File info
  http.get(`${BASE}/files/:fileId`, () => {
    return HttpResponse.json({
      file_id: 'file-001',
      filename: 'test.pdf',
      file_type: 'pdf',
      parse_status: 'review_pending',
      draft_count: 3,
      low_confidence_count: 1,
      created_at: '2024-01-01T00:00:00Z',
      updated_at: '2024-01-01T00:00:00Z',
    })
  }),


  // File pages
  http.get(`${BASE}/files/:fileId/pages`, () => {
    return HttpResponse.json({
      file_id: 'file-001',
      total_pages: 1,
      pages: [
        {
          page_no: 1,
          page_image_url: '/storage/pages/file-001/page_1.png',
          markdown_url: '/storage/pages/file-001/page_1.md',
          json_url: '/storage/pages/file-001/page_1.json',
        },
      ],
    })
  }),

  // Retry file
  http.post(`${BASE}/files/:fileId/retry`, () => {
    return HttpResponse.json({
      task_id: 'task-retry-001',
      parse_status: 'parsing',
      polling_url: '/api/v1/tasks/task-retry-001',
    })
  }),

  // List drafts
  http.get(`${BASE}/question-drafts`, () => {
    return HttpResponse.json({
      total: mockDrafts.length,
      page: 1,
      page_size: 20,
      items: mockDrafts,
    })
  }),

  // Get draft metadata suggestions
  http.get(`${BASE}/question-drafts/:draftId/metadata-suggestions`, () => {
    return HttpResponse.json([])
  }),

  // Get draft ingestion issues
  http.get(`${BASE}/question-drafts/:draftId/ingestion-issues`, () => {
    return HttpResponse.json([])
  }),

  // Get draft detail
  http.get(`${BASE}/question-drafts/:draftId`, ({ params }) => {
    const draft = mockDrafts.find((d) => d.draft_id === params.draftId)
    if (!draft) return new HttpResponse(null, { status: 404 })
    return HttpResponse.json({
      ...mockDraftDetail,
      ...draft,
      binding_detail: params.draftId === 'draft-002'
        ? { text_sim: 0.72, source_question_id: 'source-question-001' }
        : mockDraftDetail.binding_detail,
    })
  }),

  // Get draft source trace
  http.get(`${BASE}/question-drafts/:draftId/source`, ({ params }) => {
    if (params.draftId !== 'draft-001') return new HttpResponse(null, { status: 404 })
    return HttpResponse.json(mockDraftSource)
  }),

  // Get ZJW source question detail
  http.get(`${BASE}/zjw/questions/:sourceQuestionId`, ({ params }) => {
    if (params.sourceQuestionId !== 'source-question-001') return new HttpResponse(null, { status: 404 })
    return HttpResponse.json(mockZjwSourceQuestionDetail)
  }),

  // Get ZJW paper detail
  http.get(`${BASE}/zjw/papers/:paperId`, ({ params }) => {
    if (params.paperId !== mockZjwPaperDetail.paper.paper_id) return new HttpResponse(null, { status: 404 })
    return HttpResponse.json(mockZjwPaperDetail)
  }),

  // Retry ZJW source question
  http.post(`${BASE}/zjw/questions/:sourceQuestionId/retry`, async ({ params, request }) => {
    const body = (await request.json()) as { retry_from: string }
    return HttpResponse.json({
      ok: true,
      retry_from: body.retry_from,
      source_question_id: params.sourceQuestionId,
      task_id: body.retry_from === 'classify' ? 'task-zjw-question-retry' : null,
      polling_url: body.retry_from === 'classify' ? '/api/v1/tasks/task-zjw-question-retry' : null,
      message: '题目级重试已提交',
    })
  }),

  // Retry ZJW paper
  http.post(`${BASE}/zjw/papers/:paperId/retry`, async ({ params, request }) => {
    const body = (await request.json()) as { retry_from: string }
    return HttpResponse.json({
      ok: true,
      retry_from: body.retry_from,
      paper_id: params.paperId,
      task_id: ['mineru', 'split'].includes(body.retry_from) ? 'task-zjw-paper-retry' : null,
      polling_url: ['mineru', 'split'].includes(body.retry_from) ? '/api/v1/tasks/task-zjw-paper-retry' : null,
      message: '试卷级重试已提交',
    })
  }),

  // Patch draft
  http.patch(`${BASE}/question-drafts/:draftId`, async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>
    return HttpResponse.json({
      draft_id: 'draft-001',
      version: ((body.version as number) || 1) + 1,
      review_status: 'corrected',
      updated_at: '2024-01-02T00:00:00Z',
    })
  }),


  // LLM correct draft
  http.post(`${BASE}/question-drafts/:draftId/llm-correct`, () => {
    return HttpResponse.json({
      task_id: 'task-llm-001',
      llm_status: 'correcting',
      polling_url: '/api/v1/tasks/task-llm-001',
    })
  }),

  // Split draft
  http.post(`${BASE}/question-drafts/:draftId/split`, () => {
    return HttpResponse.json({
      original_draft_id: 'draft-001',
      original_status: 'split',
      new_drafts: [
        { draft_id: 'draft-001-a', question_no: 1, review_status: 'pending', version: 1 },
        { draft_id: 'draft-001-b', question_no: 2, review_status: 'pending', version: 1 },
      ],
    })
  }),

  // Merge draft
  http.post(`${BASE}/question-drafts/:draftId/merge`, () => {
    return HttpResponse.json({
      merged_draft_id: 'draft-merged-001',
      source_status: 'merged',
      target_status: 'merged',
      new_draft: { draft_id: 'draft-merged-new', question_no: 1, review_status: 'pending', version: 1 },
    })
  }),

  // Publish draft
  http.post(`${BASE}/question-drafts/:draftId/publish`, () => {
    return HttpResponse.json({
      question_id: 'q-001',
      draft_id: 'draft-001',
      quality_status: 'published',
    })
  }),

  // Publish draft into an existing question
  http.post(`${BASE}/question-drafts/:draftId/publish-to-question`, async ({ params, request }) => {
    const body = (await request.json()) as { question_id: string }
    return HttpResponse.json({
      question_id: body.question_id,
      draft_id: params.draftId,
      quality_status: 'published',
    })
  }),

  // Batch publish
  http.post(`${BASE}/question-drafts/batch-publish`, async ({ request }) => {
    const body = (await request.json()) as { draft_ids: string[] }
    return HttpResponse.json({
      data: {
        succeeded: body.draft_ids.map((id) => ({
          draft_id: id,
          question_id: `q-${id}`,
        })),
        failed: [],
      },
      summary: {
        total: body.draft_ids.length,
        success_count: body.draft_ids.length,
        failed_count: 0,
      },
    })
  }),

  // Delete draft
  http.delete(`${BASE}/question-drafts/:draftId`, () => {
    return new HttpResponse(null, { status: 204 })
  }),

  // Search questions
  http.get(`${BASE}/questions/search`, () => {
    return HttpResponse.json({
      total: mockQuestions.length,
      page: 1,
      page_size: 20,
      items: mockQuestions,
    })
  }),

  // Get question ZJW source history
  http.get(`${BASE}/questions/:questionId/zjw-source-history`, ({ params }) => {
    if (params.questionId !== mockQuestionZjwSourceHistory.question_id) {
      return new HttpResponse(null, { status: 404 })
    }
    return HttpResponse.json(mockQuestionZjwSourceHistory)
  }),

  // Get question detail
  http.get(`${BASE}/questions/:questionId`, ({ params }) => {
    if (params.questionId !== mockQuestionDetail.question_id) return new HttpResponse(null, { status: 404 })
    return HttpResponse.json(mockQuestionDetail)
  }),
]
