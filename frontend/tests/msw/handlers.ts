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

// 当前新建默认单路视觉；旧整卷组卷网选项只保留弃用标记。
export const mineruRegionOption = {
  pipeline_version: 'mineru-region-v1',
  recognition_mode: 'vision_llm',
  recognition_strategy: 'single-vision-v1',
  review_policy: 'two-human-gates-v1',
  enabled: true,
  configured: true,
  available: true,
  reason: null,
}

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

export const zjwQuestionOption = {
  pipeline_version: 'zjw-question-llm-v1',
  recognition_mode: 'vision_llm',
  available: true,
  reason: null,
  model_name: 'vision',
  cookie_available: true,
}

const recognitionOptions = {
  pdf_upload_limits: pdfUploadLimits,
  layout: { available: true, reason: null, model_name: null, shared: false },
  modes: [
    {
      value: 'mineru_llm',
      label: 'MinerU + LLM',
      available: true,
      reason: null,
      model_name: null,
      shared: false,
    },
  ],
  default_mode: 'mineru_llm',
  mineru_region: mineruRegionOption,
  zjw_mineru_region: zjwMineruRegionOption,
  zjw_question: zjwQuestionOption,
}

export const handlers: RequestHandler[] = [
  http.get('http://localhost:3000/api/v1/imports/:jobId/reprocess-config', () => HttpResponse.json({
    original: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: [], warnings: [] },
    current: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: [], warnings: [] },
    can_inherit: true, inherit_reason: null, current_error: null,
  })),
  http.get('http://localhost:3000/api/v1/settings/process-policies/:purpose', ({ params }) =>
    HttpResponse.json({ purpose: params.purpose, version: 1, parameters: { max_input_chars: 200000, timeout_seconds: 600, max_output_tokens: 32768 }, editable_fields: ['max_input_chars', 'timeout_seconds', 'max_output_tokens'], fixed_parameters: { response_format: 'json_object', max_attempts: 1 }, initialization_source: 'test-fixture', created_at: '2026-10-10T00:00:00Z' }),
  ),
  http.get('http://localhost:3000/api/v1/imports/recognition-options', () =>
    HttpResponse.json(recognitionOptions),
  ),
]
