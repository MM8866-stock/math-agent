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

export type ImportJobStage =
  | 'preparing_pdf'
  | 'mineru'
  | 'splitting'
  | 'embedding'
  | 'deduplicating'
  | 'routing'

export interface SplitSelectionRequest {
  split_strategy?: 'rule' | 'llm'
  llm_cost_acknowledged?: boolean
  expected_analyzer_generation?: number
}

export interface SplitUsageDto {
  validated_windows: number
  total_windows: number
  consumed_units: number
  limit_units: number
  runtime_ms: number
  runtime_limit_ms: number
  fallback_used: boolean
}

export interface SplitSummaryDto {
  split_strategy?: 'rule' | 'llm'
  split_model?: string | null
  split_config_version?: number | null
  split_usage?: SplitUsageDto | null
}

export interface SplitOptionsDto {
  default_strategy: 'rule'
  strategies: Array<{ value: 'rule' | 'llm'; available: boolean; reason_code: string | null }>
  analyzer: { model_name: string; config_version: number; generation: number; provider_name: string;
    fallback_provider_name: string | null; fallback_model_name: string | null } | null
  limits: { input_tokens: number; output_tokens: number; core_tokens: number; context_tokens: number;
    max_windows: number; max_questions: number; max_attempts: number; boundary_replans: number;
    window_deadline_ms: number; job_runtime_ms: number; job_units: number; batch_units: number;
    actor_daily_units: number; global_daily_units: number } | null
}

export interface SplitEvidenceItemDto {
  start: number
  end: number
  text: string
  reason?: 'header' | 'footer' | 'instruction' | 'unclassified'
  question_no?: string | null
}

export interface ImportJobDto extends SplitSummaryDto {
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
}

export interface ImportListParams {
  status?: string
  source?: string
  title?: string
  page?: number
  page_size?: number
}

export interface ReprocessImportRequest extends SplitSelectionRequest {
  mode: 'reparse' | 'resplit' | string
  source_job_id?: UUID
  markdown_artifact_id?: UUID
}

export interface LocalPdfMetadata extends SplitSelectionRequest {
  paper_title?: string
  subject?: string
  stage?: string
  grade?: string
  semester?: string
  exam_year?: number
  region?: string
  exam_type?: string
}

export interface FileImportDto extends SplitSummaryDto {
  duplicate: boolean
  batch_id: UUID
  paper_id: UUID
  job_id: UUID
  paper_title: string
  job_status: ImportJobStatus | string
  polling_url: string
}

export interface ZjwBatchRequest extends SplitSelectionRequest {
  urls: string | string[]
  subject?: string
  auto_paginate?: boolean
}

export interface ZjwBatchDto extends SplitSummaryDto {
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

export interface ReviewItemDto {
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
  version: number
}

export interface CandidateDto {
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

export interface ReviewContextDto {
  candidate: CandidateDto
  paper: {
    id: UUID
    paper_title: string
    standard_file_id: UUID | null
  }
  formal_question: ReviewQuestionDto | null
  source: {
    page_range: JsonObject | number[] | null
    markdown_span: JsonObject | null
    block_ids: string[] | null
  }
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

export interface ModelProviderDto {
  id: UUID
  name: string
  provider_type: string
  api_url: string | null
  target_id?: string | null
  enabled: boolean
  has_api_key: boolean
  key_mask: string
  connection_status: string | null
  last_connection_tested_at: ISODateTime | null
  version: number
  created_at: ISODateTime
  updated_at: ISODateTime
}

export interface ModelProviderCreateDto {
  name: string
  provider_type: string
  api_url?: string
  target_id?: string
  api_key: string
  enabled?: boolean
}

export interface ModelProviderUpdateDto {
  version: number
  name?: string
  api_url?: string
  target_id?: string
  api_key?: string
  replace_api_key?: boolean
  confirm_replace_api_key?: boolean
}

export interface ModelProviderPresetDto {
  id: string
  display_name: string
  provider_type: string
  api_url?: string | null
  target_id?: string | null
  auth_mode: 'bearer' | 'none'
  allowed_operations: Array<'models' | 'embedding' | 'chat'>
}

export interface ModelDiscoveryModelDto {
  id: string
  type: 'embedding' | 'chat' | 'unknown'
}

export interface ModelDiscoveryDto {
  provider_id: UUID
  revision_id: UUID
  models: ModelDiscoveryModelDto[]
  source: 'remote_api' | 'stale_cache' | 'preset'
  is_fallback: boolean
  fallback_reason:
    | 'upstream_http_403'
    | 'upstream_http_404'
    | 'upstream_http_429'
    | 'upstream_http_5xx'
    | 'upstream_timeout'
    | 'upstream_network_error'
    | 'upstream_invalid_response'
    | null
  stale: boolean
  fetched_at: ISODateTime | null
}

export interface EmbeddingSimilarityRequest {
  binding_id: UUID
  text_a: string
  text_b: string
}

export interface EmbeddingSimilarityThresholdsDto {
  similar_candidate: number
  auto_duplicate: number
}

export interface EmbeddingSimilarityDto {
  binding_id: UUID
  model_name: string
  config_version: number
  policy_version: number
  evaluation_only: true
  similarity: number
  decision: 'auto_duplicate' | 'similar_candidate' | 'below_candidate_threshold'
  thresholds: EmbeddingSimilarityThresholdsDto
  dimensions: number
  duration_ms: number
  is_calibrated: false
  calibration_id: UUID | null
  notice: string
}

export interface ModelProviderTestDto {
  status: string
  latency_ms: number
  tested_at: ISODateTime
  version: number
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

export interface ModelBindingDto {
  id: UUID
  purpose: string
  provider_id: UUID
  model_name: string
  parameters: EmbeddingParametersDto
  config_version: number
  status: string
  namespace_state: 'trusted' | 'quarantined'
  enabled: boolean
  created_at: ISODateTime
  updated_at: ISODateTime
}

export interface ModelBindingPurposeDto {
  purpose: string
  mode?: 'legacy' | 'managed' | 'disabled'
  generation?: number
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

export type LlmPurpose = 'llm_analyzer' | 'llm_auditor'

export interface LlmParametersDto {
  schema_version: 1
  temperature: number
  max_tokens: number
  timeout_seconds: number
  response_format: { type: 'json_object' }
}

export interface LlmDraftTargetDto {
  provider_id: UUID
  model_name: string
  parameters: LlmParametersDto
}

export interface LlmDraftCreateDto extends LlmDraftTargetDto {
  fallback?: LlmDraftTargetDto | null
  fallback_data_transfer_authorized?: boolean
}

export interface LlmBindingDto extends Omit<ModelBindingDto, 'parameters' | 'purpose'> {
  purpose: LlmPurpose
  provider_revision_id: UUID
  parameters: LlmParametersDto
  prompt_version: string
  output_schema_version: string
  last_probe?: {
    operation: 'binding_test'
    status: 'succeeded' | 'failed'
    provider_revision_id: UUID
    tested_at: ISODateTime
    duration_ms: number | null
  } | null
  fallback: {
    id: UUID
    provider_revision_id: UUID
    model_name: string
    parameters: LlmParametersDto
    prompt_version: string
    output_schema_version: string
    approved_by: UUID
    approved_at: ISODateTime
  } | null
}

export interface LlmBindingPurposeDto {
  purpose: LlmPurpose
  mode: 'legacy' | 'managed' | 'disabled'
  generation: number
  active: LlmBindingDto | null
  ready: LlmBindingDto | null
  draft: LlmBindingDto | null
  versions: LlmBindingDto[]
}

export interface ActivateBindingRequest {
  version: number
  expected_generation: number
  expected_active_binding_id: UUID | null
  idempotency_key: string
}

export interface LlmActivateBindingDto {
  binding_id: UUID
  generation: number
  active_binding_id: UUID
  result: JsonObject
}

export interface MineruStatusDto {
  purpose: 'mineru_ocr'
  read_only: true
  source: 'deployment'
  configured: boolean
  status: 'configured_unverified' | 'not_configured'
}

export type MetricsWindow = '24h' | '7d'
export type MetricsPurpose = 'question_embedding' | 'llm_analyzer' | 'llm_auditor' | 'mineru_ocr'
export type MetricsCallKind = 'diagnostic' | 'production' | 'production_split' | 'unknown'

export interface ModelMetricGroupDto {
  purpose: MetricsPurpose
  call_kind: MetricsCallKind
  logical_calls: number
  completed_calls: number
  succeeded_calls: number
  failed_calls: number
  cancelled_calls: number
  rejected_calls: number
  unknown_outcome_calls: number
  attempts: number
  success_rate: number | null
  avg_duration_ms: number | null
  p95_duration_ms: number | null
  total_tokens: number | null
  input_tokens: number | null
  output_tokens: number | null
  known_usage_count: number
  unknown_usage_count: number
  estimated_usage_count: number
}

export interface ModelCallAttemptDto {
  attempt_id: UUID
  logical_call_id: UUID
  purpose: MetricsPurpose
  call_kind: MetricsCallKind
  binding_id: UUID | null
  revision_id: UUID | null
  model: string
  operation: string
  status: string
  logical_status: 'succeeded' | 'failed' | 'cancelled' | 'rejected' | 'unknown'
  duration_ms: number
  token_usage: number | null
  usage_estimated: boolean
  fallback_reason: string | null
  task_id: UUID | null
  created_at: ISODateTime
}

export interface ModelCallPageDto {
  window: MetricsWindow
  purpose: MetricsPurpose | null
  window_start: ISODateTime
  window_end: ISODateTime
  items: ModelCallAttemptDto[]
  next_cursor: string | null
}

export interface ModelMetricsDto extends Omit<ModelCallPageDto, 'items'> {
  generated_at: ISODateTime
  groups: ModelMetricGroupDto[]
  recent_calls: ModelCallAttemptDto[]
  tasks: Array<{ task_id: UUID; logical_calls: number; attempts: number; total_tokens: number | null;
    unknown_usage_count: number; estimated_usage_count: number; last_call_at: ISODateTime }>
}

export interface ModelMetricsParams {
  window: MetricsWindow
  purpose?: MetricsPurpose
}

export interface LlmPlaygroundDto {
  binding_id: UUID
  revision_id: UUID
  config_version: number
  prompt_version: string
  output_schema_version: string
  evaluation_only: true
  output: string
  parsed_json: JsonObject | null
  json_valid: boolean
  schema_valid: boolean
  output_truncated: boolean
  error_code: 'OUTPUT_TRUNCATED' | 'SPLIT_SCHEMA_INVALID' | 'SPLIT_SOURCE_INVALID' | 'SPLIT_COVERAGE_GAP' | 'SPLIT_BOUNDARY_INCOMPLETE' | null
  tokens_used: number | null
  duration_ms: number
}
