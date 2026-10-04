// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/types.ts）。

export type UUID = string
export type ISODateTime = string
export type JsonObject = Record<string, unknown>

export interface PaginatedResponse<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export interface ApiErrorDetail {
  code: string
  message: string
  request_id?: string | null
  details?: unknown
}

export interface ApiErrorPayload {
  error: ApiErrorDetail
}

export type ImportJobStatus =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'skipped_duplicate'
  | 'result_deleted'
  | 'awaiting_region_review'

export type ImportJobStage =
  | 'preparing_pdf'
  | 'mineru'
  | 'splitting'
  | 'embedding'
  | 'deduplicating'
  | 'routing'
  | 'locating_questions'
  | 'cropping_questions'
  | 'awaiting_region_review'
  | 'extracting_questions'

export type ReviewMode = 'manual' | 'automatic'
export type SourceEdition = 'student' | 'annotated'

export interface ImportJobDto {
  id: UUID
  batch_id: UUID
  paper_id: UUID
  paper_title: string
  source: string
  status: ImportJobStatus | string
  stage: ImportJobStage | string | null
  progress: number
  error_code: string | null
  created_at: ISODateTime
  started_at: ISODateTime | null
  finished_at: ISODateTime | null
  retry_count: number
  cancel_requested: boolean
  stage_states: Record<string, JsonObject>
  recognition_mode?: 'vision_llm' | 'mineru_llm' | null
  pipeline_version?: string
  /** 规则自动审核仅由新版导入显式选择；旧响应允许缺省。 */
  review_mode?: ReviewMode
  /** 旧任务可能没有此字段。 */
  source_edition?: SourceEdition | null
  /** 临时双路识别对照实验任务；缺省表示普通导入。 */
  recognition_evaluation?: boolean
}

export interface ImportListParams {
  status?: string
  source?: string
  title?: string
  page?: number
  page_size?: number
}

export interface ReprocessImportRequest {
  mode: 'reparse' | 'resplit' | string
  source_job_id?: UUID
  markdown_artifact_id?: UUID
  pipeline_version?: 'mineru-region-v1'
  /** 新版由 pipeline_version 固定为视觉识别；不指定版本时不覆盖父快照。 */
  recognition_mode?: 'vision_llm'
}

export interface LocalPdfMetadata {
  paper_title?: string
  subject?: string
  stage?: string
  grade?: string
  semester?: string
  exam_year?: number
  region?: string
  exam_type?: string
  recognition_mode?: 'vision_llm' | 'mineru_llm'
  pipeline_version?: 'mineru-region-v1'
  review_mode?: ReviewMode
  source_edition?: SourceEdition
}

export interface FileImportDto {
  duplicate: boolean
  batch_id: UUID
  paper_id: UUID
  job_id: UUID
  paper_title: string
  job_status: ImportJobStatus | string
  polling_url: string
}

export interface ZjwBatchRequest {
  urls: string | string[]
  subject?: string
  auto_paginate?: boolean
  recognition_mode?: 'vision_llm' | 'mineru_llm'
  pipeline_version?: 'mineru-region-v1' | 'zjw-question-llm-v1'
  review_mode?: ReviewMode
  source_edition?: SourceEdition
}

export interface ZjwBatchDto {
  batch_id: UUID
  status: string
  scanned_pages: number
  discovered: number
  new: number
  skipped: number
  restricted: number
  reason: string | null
  cancel_requested: boolean
  polling_url: string
  dispatch_pending: boolean
  execution_status?: 'idle' | 'running' | 'paused' | 'completed' | 'cancelled'
  started_at?: ISODateTime | null
  paused_at?: ISODateTime | null
  completed_at?: ISODateTime | null
  execution_error?: Record<string, unknown> | null
  counts?: Record<string, number>
  items?: ZjwBatchItemDto[]
  items_truncated?: boolean
  current_item?: ZjwBatchItemDto | null
}

export interface ZjwBatchItemDto {
  id: UUID
  source_order: number
  source_url: string
  paper_title?: string | null
  paper_id?: UUID | null
  job_id?: UUID | null
  status: string
  error_code?: string | null
  error_detail?: Record<string, unknown> | null
  updated_at?: ISODateTime
}

export interface ZjwBatchSummaryDto {
  batch_id: UUID
  status: string
  execution_status?: ZjwBatchDto['execution_status']
  created_at?: ISODateTime
  discovered?: number
  new?: number
  skipped?: number
  restricted?: number
  counts?: Record<string, number>
  reason?: string | null
}

export interface ZjwBatchListDto {
  items?: ZjwBatchSummaryDto[]
  total?: number
  page?: number
  page_size?: number
}

export interface DeletionSummaryDto {
  deleted?: Record<string, number>
  retained?: Record<string, number>
  [key: string]: unknown
}

export interface PaperDto {
  id: UUID
  paper_title: string
  source_provider: string
  subject: string | null
  stage: string | null
  grade: string | null
  semester: string | null
  exam_year: number | null
  region: string | null
  exam_type: string | null
  source_citation: string | null
  question_count: number
  current_result_job_id: UUID | null
  version: number
  created_at: ISODateTime
  updated_at: ISODateTime
  source_info?: PaperSourceInfoDto
}

export interface PaperSourceInfoDto {
  source_external_id: string | null
  source_title: string | null
  original_filename: string | null
  source_url: string | null
  canonical_url: string | null
  standard_file_id: UUID | null
  content_hash: string | null
}

export interface PaperDeletionResultDto {
  paper_id: UUID
  status: 'deleted' | 'failed'
  code?: string
  message?: string
  summary?: Record<string, number>
}

export interface PaperBatchDeleteResponseDto {
  deleted_count: number
  failed_count: number
  results: PaperDeletionResultDto[]
}


export interface PaperListParams {
  q?: string
  subject?: string
  grade?: string
  exam_year?: number
  region?: string
  exam_type?: string
  source?: string
  page?: number
  page_size?: number
}

export interface PaperPatchDto {
  version: number
  paper_title?: string | null
  subject?: string | null
  stage?: string | null
  grade?: string | null
  semester?: string | null
  exam_year?: number | null
  region?: string | null
  exam_type?: string | null
}

export interface PaperQuestionDto {
  question_id: UUID
  question_number: number
  source_order: number
  question_no: string | null
  question_type: string
  stem_text: string
  quality_status: string
  candidate_id: UUID | null
  candidate_status: string | null
  duplicate_of_question_id: UUID | null
}

export interface ProcessingHistoryDto {
  id: UUID
  job_type: string
  status: string
  stage: string | null
  progress: number
  error_code: string | null
  parent_job_id: UUID | null
  is_current_result: boolean
  started_at: ISODateTime | null
  finished_at: ISODateTime | null
  created_at: ISODateTime
}

export interface AuditEventDto {
  id: UUID
  action: string
  actor_user_id: UUID | null
  actor_role: string | null
  changes: JsonObject | null
  reason: string | null
  evidence: JsonObject | null
  created_at: ISODateTime
}

export type QuestionType = 'choice' | 'fill_blank' | 'subjective' | 'proof' | 'unknown'
export type QuestionQuality = 'active' | 'provisional'

export interface QuestionFigureDto {
  artifact_id: UUID
  path: string
  /** Absence/null means unclassified; each reference has its own role. */
  role?: 'stem' | 'solution' | null
}

export interface QuestionDto {
  id: UUID
  question_number: number
  question_type: QuestionType | string
  stem_text: string
  quality_status: QuestionQuality | string
  subject: string | null
  stage: string | null
  grade: string | null
  difficulty_score: number | null
  difficulty_label: string | null
  paper_count: number
  version: number
  created_at: ISODateTime
  updated_at: ISODateTime
  options_json?: unknown
  answer_text?: string | null
  solution_text?: string | null
  formulas?: unknown
  figures?: QuestionFigureDto[] | null
  content_fingerprint?: string
  knowledge_points?: unknown
}

export interface QuestionDeletionResultDto {
  /** 删除题目时被解除引用的试卷数量。 */
  detached_papers: number
  paper_ids: UUID[]
}

export interface QuestionListParams {
  q?: string
  subject?: string
  question_type?: QuestionType | string
  grade?: string
  exam_year?: number
  region?: string
  exam_type?: string
  quality_status?: QuestionQuality | string
  page?: number
  page_size?: number
}

export interface QuestionPatchDto {
  version: number
  question_type?: QuestionType | string
  stem_text?: string
  options_json?: unknown
  answer_text?: string | null
  solution_text?: string | null
  formulas?: unknown
  figures?: QuestionFigureDto[] | null
  subject?: string | null
  stage?: string | null
  grade?: string | null
  knowledge_points?: unknown
  difficulty_score?: number | null
  difficulty_label?: string | null
}

export interface QuestionPaperDto {
  paper_id: UUID
  paper_title: string
  source_order: number
  question_no: string | null
  source_citation: string | null
  exam_year: number | null
  region: string | null
  exam_type: string | null
}

export interface DuplicateCandidateDto {
  id: UUID
  paper_id: UUID
  paper_title: string
  question_no: string | null
  question_type: string
  stem_text: string
  status: string
  duplicate_similarity: number | null
  duplicate_evidence: JsonObject | null
  created_at: ISODateTime
}

export interface SimilarQuestionDto extends QuestionDto {
  similarity: number
  structural_match: boolean
  differences: JsonObject
}

export interface SimilarQuestionsResponse {
  items: SimilarQuestionDto[]
  embedding_version: string | null
}

export interface ReviewListParams {
  route?: 'required' | 'provisional'
  paper_id?: UUID
  question_type?: QuestionType | string
  page?: number
  page_size?: number
}

/** 审核队列中的一条候选项摘要。 */
/** 双路识别只读证据；任何状态均不代表人工批准。 */
export interface RecognitionReviewSummaryDto {
  comparison_status: 'agreed' | 'conflicted' | 'incomplete'
  recheck_status: 'not_needed' | 'claimed' | 'succeeded' | 'uncertain' | 'failed' | 'outcome_unknown'
  unresolved_count: number
  suggestion_source: 'a' | 'b' | 'recheck' | null
  evidence_path: string
}

export interface RecognitionFieldsDto {
  stem_markdown: string
  options: { label: string; text: string }[]
  answer: string
  solution: string
}
export interface RecognitionConflictDto {
  id: string
  field: string
  a: { text: string; start: number; end: number }
  b: { text: string; start: number; end: number }
}
export interface RecognitionAssetDto {
  artifact_id: UUID
  sha256: string
  path: string
}
export interface RecognitionEvidenceDto {
  assets?: RecognitionAssetDto[]
  status?: string | null
  seconds?: number | null
  error?: string | null
  original?: unknown
}
export interface RecognitionReviewDetailDto {
  question_key: string
  candidate_version: number
  source: SourceComparisonDto
  a: RecognitionEvidenceDto & { result?: RecognitionFieldsDto | null; original?: { raw?: unknown; result?: RecognitionFieldsDto | null; markdown?: string } }
  b: RecognitionEvidenceDto & { result?: RecognitionFieldsDto | null; original?: { raw?: unknown; result?: RecognitionFieldsDto | null; markdown?: string } }
  comparison: (RecognitionEvidenceDto & { conflicts?: RecognitionConflictDto[] }) | null
  recheck: (RecognitionEvidenceDto & { call_count?: number; suggestion?: RecognitionFieldsDto; explanations?: Record<string, string>; unresolved?: string[] }) | null
}

export interface ReviewItemDto {
  recognition_review?: RecognitionReviewSummaryDto | null
  id: UUID
  review_route: 'required' | 'provisional'
  status: string
  question_type: string
  stem_text: string
  question_no: string | null
  paper_id: UUID
  paper_title: string
  question_id: UUID | null
  quality_status: string | null
  question_version: number | null
  version: number
}

export interface ReviewBatchItemDto {
  id: UUID
  version: number
  question_version?: number
  bundle_hash?: string
  content_hash?: string
}

export interface ReviewBatchDto {
  action: 'approve' | 'reject' | 'delete'
  items: ReviewBatchItemDto[]
  reason?: string
  labels?: string[]
}

export interface CandidateDto {
  recognition_review?: RecognitionReviewSummaryDto | null
  id: UUID
  status: string
  question_type: string
  stem_text: string
  options_json: unknown
  answer_text: string | null
  solution_text: string | null
  formulas: unknown
  figures: QuestionFigureDto[] | null
  content_fingerprint: string
  embedding_status: string | null
  version: number
  hard_gate_failed: boolean
  duplicate_of_question_id: UUID | null
  question_no?: string | null
  page_range?: JsonObject | number[] | null
  markdown_span?: JsonObject | null
  block_ids?: string[] | null
  split_evidence?: JsonObject | null
  duplicate_evidence?: JsonObject | null
  /** 新版确认包摘要。与 content_hash 同时存在时按第二次审核处理。 */
  bundle_hash?: string | null
  content_hash?: string | null
}

export interface ReviewQuestionDto {
  id: UUID
  question_number: number
  question_type: QuestionType | string
  stem_text: string
  options_json: unknown
  answer_text: string | null
  solution_text: string | null
  quality_status: QuestionQuality | string
  version: number
}

export interface ReviewPresentationDto {
  markdown: string
  stem_text: string
  options: string[]
  question_type: string
}

export interface ReviewContextDto {
  candidate: CandidateDto
  paper: {
    id: UUID
    paper_title: string
    standard_file_id: UUID | null
    source_url: string | null
  }
  formal_question: ReviewQuestionDto | null
  source: {
    page_range: JsonObject | number[] | null
    markdown_span: JsonObject | null
    block_ids: string[] | null
  }
  presentation?: ReviewPresentationDto | null
  relation_id: UUID | null
}

export interface CandidatePatchDto {
  version: number
  question_type?: QuestionType | string
  stem_text?: string
  options_json?: unknown
  answer_text?: string | null
  solution_text?: string | null
  formulas?: unknown
  figures?: QuestionFigureDto[] | null
}

export interface ReviewActionDto {
  version: number
  question_version?: number
  bundle_hash?: string
  content_hash?: string
  reason?: string
  labels?: string[]
}

export interface SourceComparisonPartDto {
  part_id: string
  role: string | null
  page_no: number | null
  rect: number[] | null
  image_sha256: string | null
  image_path: string
  page_preview_path?: string
}

export interface SourceFigureAssetDto {
  figure_id: string | null
  source_part_id: string | null
  artifact_id: string | null
  sha256: string | null
  path: string | null
}

export interface SourceComparisonDto {
  source_type?: 'zjw_question'
  candidate_id: UUID
  version: number
  question_key: string | null
  bundle_hash: string
  content_hash: string
  input_fingerprint: string | null
  region_revision: number | null
  bound_region_revision: number | null
  crop_pdf_path: string | null
  crop_pdf_sha256: string | null
  parts: SourceComparisonPartDto[]
  field_refs: Record<string, string[]>
  figure_assets: SourceFigureAssetDto[]
  answer_state: string | null
  solution_state: string | null
}

export interface FigureSupplementDto {
  version: number
  source_part_id: string
  rect: [number, number, number, number]
  reason: string
  bundle_hash: string
}

export interface FigureSupplementResultDto {
  artifact_id: UUID
  path: string
  sha256: string
  content_hash: string | null
  bundle_hash: string
  version: number
}

export interface ReviewPolicyDto {
  version: number
  auto_approve_enabled: boolean
  auto_approve_min_confidence: number
  provisional_min_confidence: number
  random_sample_rate: number
  similar_candidate_threshold: number
  auto_duplicate_threshold: number
}

export type ProviderApiStyle = 'chat_completions' | 'responses' | 'anthropic_messages' | 'google_generative_ai'

export type ThinkingLevel = 'off' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'

export interface ModelProviderModelDto {
  id: string
  display_name: string | null
  alias: string | null
  context_window: number
  max_output_tokens: number
  thinking_levels: ThinkingLevel[]
  default_thinking_level: ThinkingLevel | null
  supports_reasoning: boolean
  supports_chat: boolean
  supports_embeddings: boolean
  supports_images: boolean | null
  supports_documents: boolean | null
  supports_tools: boolean
  supports_structured_output: boolean
  supports_temperature: boolean
  available_for_subagents: boolean
  capabilities: Record<string, unknown>
  source: 'remote' | 'cache' | 'custom' | 'legacy'
  /** 每百万输入/输出 token 的人民币单价；为空表示未定价。 */
  input_price?: string | null
  output_price?: string | null
  price_updated_at?: ISODateTime | null
}

export interface ModelProviderDto {
  id: UUID
  name: string
  provider_type: string
  api_url: string
  enabled: boolean
  has_api_key: boolean
  key_mask: string
  connection_status: string | null
  last_connection_tested_at: ISODateTime | null
  version: number
  created_at: ISODateTime
  updated_at: ISODateTime
  api_style: ProviderApiStyle
  models: ModelProviderModelDto[]
  header_names: string[]
  header_masks: Record<string, string>
}

export interface ModelProviderModelInputDto extends Omit<ModelProviderModelDto, 'source'> {
  source?: 'remote' | 'custom' | 'legacy'
}

export interface ModelProviderCreateDto {
  name: string
  provider_type?: string
  api_url: string
  api_key: string
  model_name?: string
  enabled?: boolean
  api_style?: ProviderApiStyle
  headers?: Record<string, string>
  models?: ModelProviderModelInputDto[]
}

export interface ModelProviderProbeRequestDto {
  api_url: string
  api_key: string
  model_name: string
}

export interface ModelProviderProbeDto {
  status: string
  latency_ms: number
  tested_at: ISODateTime
  expected_dimension: number
  response_dimension: number | null
  response_model: string | null
  failure_reason: string | null
}

export interface ModelProviderModelDiscoveryRequestDto {
  api_url: string
  api_key?: string
  api_style?: ProviderApiStyle
  headers?: Record<string, string>
  provider_id?: string
}

export interface ModelProviderModelItemDto extends ModelProviderModelDto {
  owned_by: string | null
}

export interface ModelProviderModelsDto {
  status: 'success' | 'failed'
  latency_ms: number
  fetched_at: ISODateTime
  models: ModelProviderModelItemDto[]
  truncated: boolean
  failure_reason: string | null
}

export interface ModelProviderUpdateDto {
  version: number
  name?: string
  api_url?: string
  api_key?: string
  replace_api_key?: boolean
  confirm_replace_api_key?: boolean
  api_style?: ProviderApiStyle
  headers?: Record<string, string>
  models?: ModelProviderModelInputDto[]
  clear_headers?: boolean
}

export interface ModelProviderTestDto {
  status: string
  latency_ms: number
  tested_at: ISODateTime
  version: number
  /** 本次实际验证的能力：向量、对话，或不指定模型的 /models 通用发现。 */
  probe_kind: 'embedding' | 'chat' | 'models'
  /** 命中的用途绑定；没有任何绑定时为 null。 */
  purpose: string | null
  /** 实际发出的模型名；通用发现不指定模型时为 null。 */
  model_name: string | null
  failure_reason: string | null
}

/** 连接测试失败时 error.details 的结构；不含任何密钥。 */
export interface ModelProviderTestFailureDetails {
  status?: string
  /** 这次测试在后端写入的配置版本；成功与失败都会推进版本。 */
  version?: number
  tested_at?: ISODateTime
  probe_kind?: 'embedding' | 'chat' | 'models'
  purpose?: string | null
  model_name?: string | null
  failure_reason?: string | null
}

export interface EmbeddingParametersDto {
  dimension: number
  encoding_format: 'float'
  batch_size: number
  max_concurrency: number
  timeout_seconds: number
  max_attempts: number
  max_input_tokens: number
  batch_token_budget: number
  vector_text_version: 'question-v1'
  api_path: string
}

export interface QuestionSplitParametersDto {
  temperature: number
  top_p: number
  max_output_tokens: number
  timeout_seconds: number
  max_attempts: number
  max_input_chars: number
  response_format: 'json_object' | 'text'
  prompt_version: 'split-v1'
  api_path: string
}

export interface ModelBindingDto {
  id: UUID
  purpose: string
  provider_id: UUID
  model_name: string
  parameters: EmbeddingParametersDto | QuestionSplitParametersDto
  config_version: number
  status: string
  namespace_state: 'trusted' | 'quarantined'
  enabled: boolean
  created_at: ISODateTime
  updated_at: ISODateTime
}

/** 先裁题流水线的三个裁剪用途：题目定位、视觉识别、逐题文本识别。 */
export type RecognitionPurpose =
  | 'question_recognize_independent'
  | 'question_recognition_compare'
  | 'question_recognition_recheck'

export type RegionPurpose = RecognitionPurpose
  | 'question_layout'
  | 'question_extract_vision'
  | 'question_extract_text'

/** 所有走对话补全、共用同一套参数契约的用途：切题与裁剪三用途。 */
export type ChatBindingPurpose = 'question_split' | RegionPurpose

export interface ModelBindingPurposeDto {
  purpose: string
  active: ModelBindingDto | null
  ready: ModelBindingDto | null
  draft: ModelBindingDto | null
  versions: ModelBindingDto[]
  latest_rebuild: EmbeddingRebuildDto | null
}

export interface EmbeddingRebuildDto {
  id: UUID
  old_binding_id: UUID | null
  new_binding_id: UUID
  status: string
  total_count: number
  processed_count: number
  failed_count: number
  progress: number
  current_error: string | null
  cancel_requested: boolean
  retry_count: number
  started_at: ISODateTime | null
  completed_at: ISODateTime | null
}

export interface ActivateBindingDto {
  binding_id: UUID
  activated: boolean
  rebuild: EmbeddingRebuildDto | null
}

// 模型用量与费用统计：金额一律用微元（百万分之一元）整数传输，前端只做展示换算。

/** 用量统计的时间窗；`all` 表示全部历史。 */
export type ModelUsageWindow = 'today' | '7d' | '30d' | 'all'

/** 导入任务列表的排序方式。 */
export type ModelUsageSort = 'recent' | 'tokens' | 'cost'

/** 趋势分桶粒度：跨度超过 60 天的“全部”按月，其余按天。 */
export type ModelUsageGranularity = 'day' | 'month'

/** 用量总计：调用次数、输入/输出 token 与费用。 */
export interface ModelUsageTotalsDto {
  calls: number
  input_tokens: number
  output_tokens: number
  total_tokens: number
  cost_micros: number | null
}

/** 总览汇总：在总计之外补充失败、未返回用量与未定价的调用次数。 */
export interface ModelUsageSummaryTotalsDto extends ModelUsageTotalsDto {
  failed_calls: number
  unknown_usage_calls: number
  unpriced_calls: number
}

/** 趋势图上的一个时间桶。 */
export interface ModelUsageSeriesPointDto {
  bucket: string
  calls: number
  input_tokens: number
  output_tokens: number
  cost_micros: number | null
}

/** 按用途分组的用量；用途为 `tests` 时代表连接测试。 */
export interface ModelUsagePurposeDto extends ModelUsageTotalsDto {
  purpose: string
}

/** 按模型分组的用量与当前单价；单价为空表示未定价。 */
export interface ModelUsageModelDto {
  provider_model_id: UUID | null
  provider_name: string
  model: string
  calls: number
  total_tokens: number
  cost_micros: number | null
  input_price: string | null
  output_price: string | null
}

/** 用量总览响应。 */
export interface ModelUsageSummaryDto {
  window: ModelUsageWindow
  window_start: ISODateTime
  window_end: ISODateTime
  summary: ModelUsageSummaryTotalsDto
  series_granularity: ModelUsageGranularity
  series: ModelUsageSeriesPointDto[]
  by_purpose: ModelUsagePurposeDto[]
  by_model: ModelUsageModelDto[]
}

/** 导入任务维度的用量汇总；任务已删除时只保留用量，`task_exists` 为 false。 */
export interface ModelUsageTaskDto {
  task_id: UUID
  title: string
  task_exists: boolean
  status: string
  calls: number
  failed_calls: number
  unknown_usage_calls: number
  input_tokens: number
  output_tokens: number
  total_tokens: number
  cost_micros: number | null
  first_call_at: ISODateTime
  last_call_at: ISODateTime
}

/** 导入任务用量列表的分页结果。 */
export interface ModelUsageTaskPageDto {
  total: number
  page: number
  page_size: number
  sort: ModelUsageSort
  items: ModelUsageTaskDto[]
}

/** 单次模型调用明细；`attempt` 是同一逻辑调用内的第几次尝试。 */
export interface ModelUsageCallDto {
  attempt_id: UUID
  logical_call_id: UUID
  created_at: ISODateTime
  purpose: string
  model: string
  status: string
  attempt: number
  duration_ms: number
  input_tokens: number | null
  output_tokens: number | null
  cost_micros: number | null
}

/** 单个导入任务的用量明细；调用数超过上限时 `truncated` 为 true。 */
export interface ModelUsageTaskDetailDto {
  task: ModelUsageTaskDto
  by_purpose: ModelUsagePurposeDto[]
  calls: ModelUsageCallDto[]
  truncated: boolean
}

/** 设置模型单价；两个价格必须同时给出或同时留空，补算默认执行。 */
export interface ModelPriceUpdateDto {
  input_price: string | null
  output_price: string | null
  backfill_unpriced: boolean
}

/** 单价保存结果，`backfilled` 是本次补算的历史调用条数。 */
export interface ModelPriceResultDto {
  provider_model_id: UUID
  input_price: string | null
  output_price: string | null
  price_updated_at: ISODateTime | null
  backfilled: number
}
