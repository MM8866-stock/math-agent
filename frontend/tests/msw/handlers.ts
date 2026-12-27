// 模块职责：前端自动化测试（frontend/tests/msw/handlers.ts）。

import { http, HttpResponse, type RequestHandler } from 'msw'

export const pdfUploadLimits = {
  max_file_bytes: 100 * 1024 * 1024,
  max_pages: 40,
  max_render_pixels: 9_000_000,
  crop_dpi: 170,
  page_preview_dpi: 130,
  max_asset_bytes: 8 * 1024 * 1024,
  max_question_image_bytes: 48 * 1024 * 1024,
  max_questions: 80,
  max_layout_blocks: 400,
  max_layout_input_chars: 200_000,
}

// 当前缺省夹具：PDF 规则字段组装＋独立图文审核，组卷网逐题仍用视觉识别。
// 旧整卷组卷网选项只保留历史兼容字段，新入口不再读取它。
export const mineruRegionOption = {
  pipeline_version: 'mineru-region-v1',
  recognition_mode: 'mineru',
  recognition_strategy: 'rule-assembly-ai-review-v1',
  review_policy: 'ai-exception-review-v1',
  review_mode: 'automatic',
  model_name: 'vision',
  review_model_name: 'review',
  enabled: true,
  configured: true,
  available: true,
  reason: null,
}

/** 旧整卷组卷网入口的冻结快照；新入口不读取，仅历史读取与兼容回归使用。 */
export const zjwMineruRegionOption = {
  deprecated: true,
  deprecation_reason: '组卷网整卷已弃用，仅保留历史兼容',
  pipeline_version: 'mineru-region-v1',
  recognition_mode: 'vision_llm',
  review_policy: 'two-human-gates-v1',
  enabled: true,
  configured: true,
  available: true,
  reason: null,
}

/** 组卷网逐题入口的新策略夹具；缺任一项都应判定不可用。 */
export const zjwQuestionOption = {
  pipeline_version: 'zjw-question-llm-v1',
  recognition_mode: 'vision_llm',
  recognition_strategy: 'primary-with-ai-review-v1',
  review_policy: 'ai-exception-review-v1',
  review_mode: 'automatic',
  available: true,
  reason: null,
  model_name: 'vision',
  review_model_name: 'review',
  cookie_available: true,
}

const recognitionOptions = {
  pdf_upload_limits: pdfUploadLimits,
  layout: { available: true, reason: null, model_name: null, shared: false },
  // modes 是旧区域流程只选识别模式的入口，后端保留形状但一律不可用；新入口不读取它。
  modes: [
    { value: 'mineru_llm', label: 'MinerU + LLM', available: false, reason: '旧区域流程已退役', model_name: 'text', shared: false },
    { value: 'vision_llm', label: '视觉 LLM', available: false, reason: '旧区域流程已退役', model_name: 'vision', shared: false },
  ],
  default_mode: null,
  mineru_region: mineruRegionOption,
  // 旧整卷组卷网选项仍由后端返回，前端新入口不再读取它。
  zjw_mineru_region: zjwMineruRegionOption,
  zjw_question: zjwQuestionOption,
}

export const handlers: RequestHandler[] = [
  http.get('http://localhost:3000/api/v1/learning/pending-works', () => HttpResponse.json([])),
  http.get('http://localhost:3000/api/v1/learning/students/:id/summary', ({ request }) => HttpResponse.json({
    range: new URL(request.url).searchParams.get('range'), works: 0, judged: 0, correct: 0, partial: 0,
    incorrect: 0, blank: 0, causes: {}, weak: [],
  })),
  http.get('http://localhost:3000/api/v1/learning/students/:id/sprint-insights', ({ request }) => HttpResponse.json({
    range: new URL(request.url).searchParams.get('range') ?? '30d',
    sources: { total_runs: 0, exam_runs: 0, work_runs: 0 },
    judged: 0, correct: 0, partial: 0, incorrect: 0, blank: 0,
    loss_split: {
      recoverable_count: 0, capability_count: 0, unclassified_count: 0,
      recoverable_lost: 0, capability_lost: 0, scored_mistake_count: 0,
    },
    causes: {}, pitfalls: [], topics: [],
    exam_slots: {
      included_exams: 0, drill_runs: 0, excluded_runs: 0, unmatched_items: 0,
      target_score: null, avg_full_score: null, recent_avg_score: null, gap_score: null,
      avg_recoverable_lost: 0, avg_base_mid_lost: 0, zones: [],
    },
    sprint_note: null,
    sprint_note_shared: false,
    mistake_totals: { todo: 0, corrected: 0, mastered: 0 },
    exam_matrix: { complete_exams: [], reference_exams: [], band_matrix: [], delta_summary: null },
    effective_strengths: [],
    archive_index: [],
    review_plan: [],
  })),
  http.get('http://localhost:3000/api/v1/learning/students/:id/mistakes', () => HttpResponse.json([])),
  http.put('http://localhost:3000/api/v1/learning/students/:id/mistakes/:workId/:index', () =>
    new HttpResponse(null, { status: 204 })),
  http.patch('http://localhost:3000/api/v1/learning/students/:id/sprint-note', async ({ request }) => {
    const body = await request.json() as { sprint_note?: string | null, sprint_note_shared?: boolean }
    return HttpResponse.json({
      sprint_note: body.sprint_note?.trim() || null,
      sprint_note_shared: Boolean(body.sprint_note_shared),
    })
  }),
  http.get('http://localhost:3000/api/v1/learning/students/:id/gradings/:runId/redo-suggestions', () =>
    HttpResponse.json({ task_id: null, task_title: null, suggested_mastered: [], repeated_failed: [] })),
  http.post('http://localhost:3000/api/v1/learning/students/:id/gradings/:runId/apply-redo-review', () =>
    new HttpResponse(null, { status: 204 })),
  http.patch('http://localhost:3000/api/v1/learning/students/:id/review-plan', async ({ request }) => {
    const body = await request.json() as { items?: unknown[] }
    return HttpResponse.json(body.items ?? [])
  }),
  http.post('http://localhost:3000/api/v1/learning/students/:id/handout-plan', async ({ request }) => {
    const body = await request.json() as { title?: string; days?: number }
    return HttpResponse.json({
      title: body.title ?? '高三数学专项提分讲义',
      student_name: '测试学生',
      days: body.days ?? 7,
      total_questions: 0,
      excluded_done_count: 0,
      region_fallback: false,
      shortfall_notes: [],
      schedule: [],
    })
  }),
  http.get('http://localhost:3000/api/v1/imports/:jobId/reprocess-config', () => HttpResponse.json({
    original: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: [], warnings: [] },
    current: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: [], warnings: [] },
    can_inherit: true, inherit_reason: null, current_error: null,
  })),
  http.get('http://localhost:3000/api/v1/settings/process-policies/:purpose', ({ params }) =>
    HttpResponse.json({ purpose: params.purpose, version: 1, parameters: { max_input_chars: 200000, timeout_seconds: 600, max_output_tokens: 32768 }, editable_fields: ['max_input_chars', 'timeout_seconds', 'max_output_tokens'], fixed_parameters: { response_format: 'json_object', max_attempts: 1 }, initialization_source: 'test-fixture', created_at: '2026-10-10T00:00:00Z' }),
  ),
  http.get('http://localhost:3000/api/v1/imports/workbench-counts', () =>
    HttpResponse.json({
      import_attention_count: 0,
      awaiting_crop_jobs: 0,
      failed_jobs: 0,
      active_jobs: 0,
      review_actionable_papers: 0,
    }),
  ),
  http.get('http://localhost:3000/api/v1/imports/recognition-options', () =>
    HttpResponse.json(recognitionOptions),
  ),
  http.get('http://localhost:3000/api/v1/imports/zjw-source-gate', () =>
    HttpResponse.json({ paused: false, reason: null, retry_after_seconds: 0, revision: 'zjw-source-gate-fixture' }),
  ),
]
