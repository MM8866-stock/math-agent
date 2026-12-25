// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/types.ts）。
/**
 * 模块职责：前后端共享的 DTO 类型定义（导入、试卷、题目、审核与模型服务设置）。
 */

import type { EnglishReadingPassageCode } from '@/lib/subjects'
import type { AiReviewDisplay } from './ai-review-display'
import type { MetadataCourseScope } from './question-metadata'

/** 后端实体主键，前端统一按字符串传递。 */
export type UUID = string
/** ISO 8601 时间字符串，由后端直接返回。 */
export type ISODateTime = string
/** 任意 JSON 对象，字段结构由后端按场景决定。 */
export type JsonObject = Record<string, unknown>

/** 列表接口统一的分页信封，items 为当前页数据。 */
export interface PaginatedResponse<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

/** 单个 API 错误的结构：稳定错误码、可展示文案与可选定位信息。 */
export interface ApiErrorDetail {
  code: string
  message: string
  request_id?: string | null
  details?: unknown
}

/** 错误响应的统一外层包装，error 承载具体错误。 */
export interface ApiErrorPayload {
  error: ApiErrorDetail
}

/** 导入任务的总体状态；后端可能返回未列出的新值，调用方需兼容字符串。 */
export type ImportJobStatus =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'skipped_duplicate'
  | 'result_deleted'
  | 'awaiting_region_review'

/** 导入流水线的当前阶段，用于展示进度细分。 */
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

/** 导入时的审核方式：人工逐题审核或按规则自动审核。 */
export type ReviewMode = 'manual' | 'automatic'
/** 来源版本：student 为学生版，annotated 为带答案或批注的教师版。 */
export type SourceEdition = 'student' | 'annotated'

/** 人工业务阶段独立于调度暂停状态；旧响应允许缺省。 */
export interface ImportWorkflowDto {
  phase: 'crop_review' | 'manual_content_required' | 'question_review' | 'finalized'
  manual_content_required: boolean
}

/** 服务端给出的免费人工接管资格及并发来源快照。 */
export interface CropRecoveryAvailabilityDto {
  available: boolean
  reason_code: string | null
  expected_source_sha256: string | null
  expected_revision: number | null
  expected_evidence_hash: string | null
}

export interface RecoverImportRegionsRequest {
  operation_id: string
  expected_source_sha256: string
  expected_revision: number | null
  expected_evidence_hash: string | null
}

/** 导入中心全局汇总计数（不受分页与状态快筛限制）。 */
export interface ImportSummaryDto {
  active_count: number
  awaiting_crop_count: number
  review_pending_count: number
  failed_count: number
  completed_count: number
}

export interface ImportListResponseDto extends PaginatedResponse<ImportJobDto> {
  summary?: ImportSummaryDto
}

/** 侧边栏全局待办角标计数。 */
export interface WorkbenchCountsDto {
  import_attention_count: number
  awaiting_crop_jobs: number
  failed_jobs: number
  active_jobs: number
  review_actionable_papers: number
}

/** 任务列表/详情投影出的批次条目重试目标（仅当前可操作失败项返回）。 */
export interface ImportRetryTargetDto {
  batch_id: UUID
  item_id: UUID
  failure_at: ISODateTime | null
  requires_confirmation: boolean
  resumes_batch: boolean
}

/** 单个导入任务的详情，用于导入列表与任务详情视图。 */
export interface ImportJobDto {
  workflow?: ImportWorkflowDto
  crop_recovery?: CropRecoveryAvailabilityDto
  id: UUID
  batch_id: UUID | null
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
  published_at?: ISODateTime | null
  retry_count: number
  /** 服务端按重试准入矩阵投影的重试入口；旧响应缺省按 failed->job 处理。 */
  retry_action?: 'job' | 'batch_item' | 'none'
  /** 当 retry_action 为 batch_item 时返回的目标条目与核对信息。 */
  retry_target?: ImportRetryTargetDto | null
  /** 组卷网清单失败项已重新入队并正等待批次依次启动（原任务状态暂为 failed）。 */
  batch_retry_queued?: boolean
  /** 服务端按可恢复技术失败题计数；旧响应缺省按 0 处理。 */
  ai_review_retryable_count?: number
  cancel_requested: boolean
  stage_states: Record<string, JsonObject>
  recognition_mode?: 'vision_llm' | 'mineru_llm' | 'mineru' | null
  /** 只读策略快照；旧任务允许缺省或 null，未知新策略保留原值。 */
  recognition_strategy?: string | null
  review_policy?: string | null
  pipeline_version?: string
  /** 规则自动审核仅由新版导入显式选择；旧响应允许缺省。 */
  review_mode?: ReviewMode
  /** 旧任务可能没有此字段。 */
  source_edition?: SourceEdition | null
  /** 临时双路识别对照实验任务；缺省表示普通导入。 */
  recognition_evaluation?: boolean
}

export type ImportSource = 'zjw' | 'local_upload'
export type ImportCompletion = 'other' | 'completed'

/** 导入任务列表的查询条件；不传完成分组时保留全部状态。 */
export interface ImportListParams {
  status?: string
  source?: string
  completion?: ImportCompletion
  title?: string
  page?: number
  page_size?: number
}

/** 重新处理导入任务的请求体：选择重新解析、重新定位或重新切题。 */
export interface ReprocessImportRequest {
  mode: 'reparse' | 'resplit' | 'relocate' | string
  /** 参数来源与流程/识别模式独立；省略时后端沿用原配置。 */
  configuration_mode?: 'inherit' | 'current'
  source_job_id?: UUID
  markdown_artifact_id?: UUID
  pipeline_version?: 'mineru-region-v1' | 'zjw-question-llm-v1'
  /** 显式选择处理流程，不隐式切换参数来源。 */
  recognition_mode?: 'vision_llm' | 'mineru_llm' | 'mineru'
}

/** 上传 PDF 时随表单提交的本地元数据，用于预填试卷信息与识别配置。 */
export interface LocalPdfMetadata {
  paper_title?: string
  subject?: string
  stage?: string
  grade?: string
  semester?: string
  exam_year?: number
  region?: string
  exam_type?: string
  recognition_mode?: 'vision_llm' | 'mineru_llm' | 'mineru'
  pipeline_version?: 'mineru-region-v1'
  review_mode?: ReviewMode
  source_edition?: SourceEdition
  metadata_course_scope?: MetadataCourseScope | null
}

/** PDF 上传接口的返回：是否命中重复以及新建的任务标识。 */
export interface FileImportDto {
  duplicate: boolean
  batch_id: UUID
  paper_id: UUID
  job_id: UUID
  paper_title: string
  job_status: ImportJobStatus | string
  polling_url: string
}

/** 创建组卷网采集批次的请求体（目标 URL 与识别配置）。 */
export interface ZjwBatchRequest {
  urls: string | string[]
  subject?: string
  grade?: string
  auto_paginate?: boolean
  recognition_mode?: 'vision_llm' | 'mineru_llm'
  pipeline_version?: 'mineru-region-v1' | 'zjw-question-llm-v1'
  review_mode?: ReviewMode
  source_edition?: SourceEdition
  metadata_course_scope?: MetadataCourseScope | null
}

/** 组卷网采集批次的进度快照，用于采集进度视图轮询。 */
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

/** 删除类接口返回的统计摘要，按类别记录删除与保留数量。 */
export interface DeletionSummaryDto {
  deleted?: Record<string, number>
  retained?: Record<string, number>
  [key: string]: unknown
}

/** 试卷详情，用于试卷列表、详情页与元数据编辑。 */
export interface PaperDto {
  id: UUID
  paper_title: string
  source_provider: string
  /** 列表直接返回来源摘要，详情仍可通过 source_info 读取完整溯源信息。 */
  source_title?: string | null
  original_filename?: string | null
  subject: string | null
  stage: string | null
  grade: string | null
  semester: string | null
  exam_year: number | null
  region: string | null
  school?: string | null
  exam_type: string | null
  source_citation: string | null
  question_count: number
  current_result_job_id: UUID | null
  version: number
  created_at: ISODateTime
  updated_at: ISODateTime
  source_info?: PaperSourceInfoDto
}

/** 试卷的来源追溯信息：外部 ID、原始文件名与标准文件引用。 */
export interface PaperSourceInfoDto {
  source_external_id: string | null
  source_title: string | null
  original_filename: string | null
  source_url: string | null
  canonical_url: string | null
  standard_file_id: UUID | null
  content_hash: string | null
}

/** 批量删除时单份试卷的删除结果。 */
export interface PaperDeletionResultDto {
  paper_id: UUID
  status: 'deleted' | 'failed'
  code?: string
  message?: string
  summary?: Record<string, number>
}

/** 批量删除试卷的汇总响应，含成功/失败数量与逐条结果。 */
export interface PaperBatchDeleteResponseDto {
  deleted_count: number
  failed_count: number
  results: PaperDeletionResultDto[]
}


/** 两库列表的服务器端排序；默认按入库时间由新到旧。 */
export interface LibrarySortParams {
  sort_by?: 'name' | 'created_at'
  sort_order?: 'asc' | 'desc'
}

/** 试卷列表的查询条件（关键词、元数据筛选、入库时间与分页）。 */
export interface PaperListParams extends LibrarySortParams {
  q?: string
  subject?: string
  grade?: string
  semester?: string
  exam_year?: number
  exam_year_max?: number
  region?: string
  school?: string
  exam_type?: string
  source?: string
  /** 包含下界、不包含上界；必须携带时区的 ISO 时间。 */
  created_from?: ISODateTime
  created_to?: ISODateTime
  page?: number
  page_size?: number
}

/** 更新试卷元数据的请求体，version 用于并发校验。 */
export interface PaperPatchDto {
  version: number
  paper_title?: string | null
  subject?: string | null
  stage?: string | null
  grade?: string | null
  semester?: string | null
  exam_year?: number | null
  region?: string | null
  school?: string | null
  exam_type?: string | null
}

/** 试评/导入 AI 解析中的知识点或方法条目。 */
export interface PaperPilotTopic {
  name: string
  note: string
}

/** 试评/导入 AI 解析中的八维难度单项。 */
export interface PaperPilotDimension {
  key: string
  name: string
  level: string | null
  score: number | null
  max_score: number
  note: string
  evidence_ref: string
}

/** 试评/导入 AI 解析的修订解析。 */
export interface PaperPilotCorrection {
  title: string
  problem: string
  fix: string
  explanation: string
  verification: string
}

/** 试卷与单题详情共用的导入 AI（试评）解析结构。 */
export interface PaperPilotSolution {
  assessment_scope?: MetadataCourseScope
  n: number
  batch: string
  version: number
  answer: string
  entry: string
  steps: string[]
  verification: string
  pitfall: string
  recheck: string
  knowledge: (PaperPilotTopic & { role: string })[]
  methods: PaperPilotTopic[]
  difficulty: PaperPilotDimension[]
  score: number | null
  correction: PaperPilotCorrection | null
  review_owner: string | null
  review_reasons: string[]
  options_json: unknown
  answer_text: string | null
  solution_text: string | null
  figures: QuestionFigureDto[]
}

/** 上海英语阅读理解/完形填空只读分区结构（与完整 stem_text 配套，不替代原文）。 */
export type EnglishGroupKind = 'reading_comprehension' | 'cloze'
/** 上海英语阅读理解明确篇别；缺失或非阅读理解一律为 null/undefined，不猜测。 */
export type EnglishReadingPassage = EnglishReadingPassageCode

export interface EnglishGroupOptionDto {
  label: string
  text: string
}

export interface EnglishGroupItemDto {
  number: string
  stem: string
  options: EnglishGroupOptionDto[]
}

export interface EnglishGroupDto {
  passage: string
  items: EnglishGroupItemDto[]
}

/** 试卷详情页的题目条目：题号、类型与质量/重复状态。 */
export interface PaperQuestionDto {
  question_id: UUID
  question_number: number
  source_order: number
  question_no: string | null
  has_zjw_annotated_source: boolean
  solution_source_id: UUID | null
  question_type: string
  english_question_kind?: string | null
  english_reading_passage?: EnglishReadingPassage | null
  english_group?: EnglishGroupDto | null
  stem_text: string
  quality_status: string
  candidate_id: UUID | null
  candidate_status: string | null
  duplicate_of_question_id: UUID | null
  pilot_solution?: PaperPilotSolution | null
}

/** 试卷的一条处理历史记录，用于历史结果列表与删除入口。 */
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

/** 一条审计事件，用于试卷或题目的操作留痕列表。 */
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

/** 题目类型；后端可能返回未列出的值，调用方需兼容字符串。 */
export type QuestionType = 'choice' | 'fill_blank' | 'subjective' | 'proof' | 'unknown'
/** 题目质量状态：active 为正式题，provisional 为暂定题。 */
export type QuestionQuality = 'active' | 'provisional'

/** 题目配图的产物引用，role 表示该图属于题干还是解答。 */
export interface QuestionFigureDto {
  artifact_id: UUID
  path: string
  /** Absence/null means unclassified; each reference has its own role. */
  role?: 'stem' | 'solution' | null
  /** 选项身份 A—H：仅题干图可关联到实际存在的选项标签，一个选项可关联多图。 */
  option_label?: string | null
  /** 候选题仍保留重复图原始引用；仅用同题保留图的 artifact_id 表达排除关系。 */
  duplicate_of?: UUID | null
  duplicate_reason?: string | null
  /** 只读：归因由服务端核定，人工提交不可指定。 */
  duplicate_origin?: 'ai' | 'manual' | null
  /** 人工移除的多余/水印配图：候选题保留原始引用以便追溯和恢复，正式展示与入库自动过滤。 */
  excluded?: boolean | null
  excluded_reason?: string | null
  /** 只读：归因由服务端核定，人工提交不可指定。 */
  excluded_origin?: 'manual' | null
}

/** 后端核对内容哈希后的字段来源，仅供展示，不能提交到内容 PATCH。 */
export interface ContentProvenanceEntryDto {
  source: 'original' | 'ai_generated' | 'human'
  content_hash: string
  model_name?: string
  provider_id?: string
  generated_at?: ISODateTime
  review_schema?: string
}

/** 缺省或空对象表示来源未知，不能推断为原文识别。 */
export interface ContentProvenanceDto {
  /** 精确引文与配图声明由上游提供，历史数据和快照在展示边界收窄。 */
  presentation?: unknown
  answer?: ContentProvenanceEntryDto | null
  analysis?: ContentProvenanceEntryDto | null
  solution?: ContentProvenanceEntryDto | null
  key_point?: ContentProvenanceEntryDto | null
  notes?: ContentProvenanceEntryDto | null
  solution_regeneration_required?: SolutionRegenerationMarkerDto | null
}

export type AiReviewCheckName =
  | 'source_completeness'
  | 'question_completeness'
  | 'figure_correspondence'
  | 'transcription'
  | 'options_and_formulas'
  | 'answer_presence'
  | 'solution_presence'
  | 'notes_presence'
  | 'solvable'
  | 'answer_correctness'
  | 'solution_consistency'

/** 历史审核记录经后端公开投影后可能缺少部分字段。 */
export interface AiReviewCheckDto {
  status?: 'passed' | 'failed' | 'uncertain' | 'deferred'
  evidence?: string
  image_ids?: string[]
}

export type AiReviewFieldName = 'stem_text' | 'options_json' | 'answer_text' | 'solution_text' | 'figures'
export type AiReviewFieldState = 'ok' | 'missing' | 'misplaced' | 'incorrect' | 'uncertain' | 'not_applicable'
export type AiReviewSourceContentState = 'present' | 'absent' | 'uncertain'

export interface AiReviewEvidenceDto {
  image_ids: string[]
  observation: string
}

/** 原文转录/归位建议；文本字段与结构化字段的值类型分别限定，不表示已应用。 */
export type AiReviewCorrectionDto = {
  source: 'original'
  reason: string
  evidence: AiReviewEvidenceDto
} & (
  | { field: 'stem_text' | 'answer_text' | 'solution_text'; value: string }
  | { field: 'options_json' | 'figures'; value: JsonObject }
)

export interface AiReviewSourceConflictDto {
  field: 'bundle.answer_state' | 'bundle.solution_state'
  declared: 'selected' | 'source_absent' | 'not_selected' | 'unknown'
  observed: AiReviewSourceContentState
  evidence: AiReviewEvidenceDto
}

export interface AiReviewIssueDto {
  code: string
  field: string
  certainty: 'confirmed' | 'uncertain'
  message: string
  evidence: AiReviewEvidenceDto
}

export interface AiReviewGeneratedContentDto {
  text: string
  source: 'ai_generated'
  reason: string
}

/** 历史 compact v2 结果保留数学结论与生成摘要；旧公开记录可能没有 schema_version。 */
export interface AiReviewCompactResultDto {
  schema_version?: 'question-ai-review-compact-v2'
  content_checks: {
    source_completeness: 'complete' | 'incomplete' | 'uncertain'
    transcription: 'consistent' | 'needs_correction' | 'uncertain'
    figure_correspondence: 'matched' | 'mismatched' | 'not_applicable' | 'uncertain'
    answer_correctness: 'correct' | 'incorrect' | 'uncertain' | 'not_checked'
    solution_consistency: 'consistent' | 'inconsistent' | 'uncertain' | 'not_checked'
  }
  source_content: { answer: AiReviewSourceContentState; solution: AiReviewSourceContentState }
  field_checks: Record<AiReviewFieldName, AiReviewFieldState>
  corrections: AiReviewCorrectionDto[]
  source_conflicts: AiReviewSourceConflictDto[]
  issues: AiReviewIssueDto[]
  generated_content: {
    answer_text: AiReviewGeneratedContentDto | null
    solution_text: AiReviewGeneratedContentDto | null
  }
}

/** 图文一致性 v3 仅核对原图转录，不解题、不判断数学正确性、不生成答案解析。 */
export interface AiReviewTranscriptionResultDto {
  schema_version: 'question-ai-review-transcription-v3'
  content_checks: {
    source_completeness: 'complete' | 'incomplete' | 'uncertain'
    transcription: 'consistent' | 'needs_correction' | 'uncertain'
    figure_correspondence: 'matched' | 'mismatched' | 'not_applicable' | 'uncertain'
  }
  source_content: { answer: AiReviewSourceContentState; solution: AiReviewSourceContentState }
  field_checks: Record<AiReviewFieldName, AiReviewFieldState>
  corrections: AiReviewCorrectionDto[]
  source_conflicts: AiReviewSourceConflictDto[]
  issues: AiReviewIssueDto[]
}

export type AiReviewV4RequiredFieldName = AiReviewFieldName | 'notes_text' | 'formulas'
export type AiReviewV4FieldName = AiReviewV4RequiredFieldName | 'analysis_text' | 'key_point_text'
export type AiReviewV4FieldChecksDto = Record<AiReviewV4RequiredFieldName, AiReviewFieldState> & {
  analysis_text?: AiReviewFieldState
  key_point_text?: AiReviewFieldState
}

/** v4 原图转录建议；certainty 不代表已应用，必须另有服务端应用记录。 */
export interface AiReviewV4CorrectionDto {
  field: AiReviewV4FieldName
  value: string | null | JsonObject | unknown[]
  source: 'original'
  certainty: 'confirmed' | 'uncertain'
  reason: string
  evidence: AiReviewEvidenceDto
}

/** 仅由服务端生成的实际保存审计，不是模型建议或 AI 生成内容。 */
export interface AiReviewAppliedCorrectionDto {
  field: Exclude<AiReviewV4FieldName, 'figures'>
  before: string | null | JsonObject | unknown[]
  after: string | null | JsonObject | unknown[]
  source: 'original'
  reason: string
  evidence: AiReviewEvidenceDto
  model: Record<string, string | number>
}

export interface AiReviewTranscriptionV4ResultDto {
  schema_version: 'question-ai-review-transcription-v4'
  content_checks: AiReviewTranscriptionResultDto['content_checks']
  source_content: AiReviewTranscriptionResultDto['source_content'] & { notes: AiReviewSourceContentState }
  field_checks: AiReviewV4FieldChecksDto
  corrections: AiReviewV4CorrectionDto[]
  source_conflicts: AiReviewSourceConflictDto[]
  issues: AiReviewIssueDto[]
  applied_corrections: AiReviewAppliedCorrectionDto[]
}

export type AiReviewV5FieldName = AiReviewV4FieldName
export type AiReviewV5UnresolvedFieldName = AiReviewV5FieldName | 'source_completeness' | 'transcription' | 'figure_correspondence'
export type AiReviewV5UnresolvedCode = 'source_incomplete' | 'source_unreadable' | 'ambiguous' | 'asset_unavailable'
export type AiReviewV5OptionLabel = 'A' | 'B' | 'C' | 'D' | 'E' | 'F' | 'G' | 'H'

/** v5 公开配图映射不包含资产路径、产物标识或源材料；修前归属可为空。 */
export interface AiReviewV5FigureBindingDto {
  figure_id: string
  role: 'stem' | 'solution' | null
  option_label: AiReviewV5OptionLabel | null
}

/** 修后归属必须明确；解析配图不能关联选项。 */
export type AiReviewV5FigureCorrectionBindingDto = { figure_id: string } & (
  | { role: 'stem'; option_label: AiReviewV5OptionLabel | null }
  | { role: 'solution'; option_label: null }
)

/** 模型仅提出完整原文替换；不以 certainty 或提案本身推断已保存。 */
export type AiReviewV5CorrectionDto = Omit<AiReviewV4CorrectionDto, 'field' | 'value'> & (
  | { field: Exclude<AiReviewV5FieldName, 'figures'>; value: AiReviewV4CorrectionDto['value'] }
  | { field: 'figures'; value: AiReviewV5FigureCorrectionBindingDto[] }
)

export interface AiReviewV5UnresolvedDto {
  field: AiReviewV5UnresolvedFieldName
  code: AiReviewV5UnresolvedCode
  message: string
  evidence: AiReviewEvidenceDto
}

/** 只有服务器生成的实际保存审计可显示为修复；figures 前后仅含安全映射。 */
export type AiReviewV5AppliedCorrectionDto = AiReviewAppliedCorrectionDto | (
  Omit<AiReviewAppliedCorrectionDto, 'field' | 'before' | 'after'> & {
    field: 'figures'
    before: AiReviewV5FigureBindingDto[]
    after: AiReviewV5FigureCorrectionBindingDto[]
  }
)

export interface AiReviewV5RepairOutcomeDto {
  field: AiReviewV5UnresolvedFieldName
  status: 'applied' | 'unresolved' | 'blocked'
  /** 服务端原因码（包括材料/结构门禁），展示时以 message 为准。 */
  code: string
  message: string
}

/** v5 的 content_checks/field_checks 已是服务端修后结论，不再套用历史 v4 前端投影。 */
export interface AiReviewTranscriptionV5ResultDto {
  schema_version: 'question-ai-review-transcription-v5'
  content_checks: AiReviewTranscriptionResultDto['content_checks']
  source_content: AiReviewTranscriptionV4ResultDto['source_content']
  field_checks: AiReviewV4FieldChecksDto
  corrections: AiReviewV5CorrectionDto[]
  unresolved: AiReviewV5UnresolvedDto[]
  source_conflicts: AiReviewSourceConflictDto[]
  issues: AiReviewIssueDto[]
  applied_corrections: AiReviewV5AppliedCorrectionDto[]
  repair_outcomes: AiReviewV5RepairOutcomeDto[]
}

export interface SolutionRegenerationMarkerDto {
  required: true
  field: 'solution_text'
  reason: string
  evidence: AiReviewEvidenceDto
  review_schema: 'question-ai-review-transcription-v6' | 'question-ai-review-transcription-v7'
  candidate_id: string
  bundle_hash: string
  input_content_hash: string
  solution_content_hash: string
  images: { image_id: string; sha256: string }[]
  model: Record<string, string | number>
}

export interface AiReviewTranscriptionV6ResultDto extends Omit<AiReviewTranscriptionV5ResultDto, 'schema_version' | 'issues' | 'unresolved' | 'repair_outcomes'> {
  schema_version: 'question-ai-review-transcription-v6'
  issues: (AiReviewIssueDto & { affected_fields: AiReviewV5FieldName[] })[]
  unresolved: (AiReviewV5UnresolvedDto & { affected_fields: AiReviewV5FieldName[] })[]
  repair_outcomes: (Omit<AiReviewV5RepairOutcomeDto, 'status'> & { status: 'applied' | 'unresolved' | 'blocked' | 'deferred' })[]
  deferred_issues: (AiReviewIssueDto & { affected_fields: AiReviewV5FieldName[] })[]
  solution_regeneration: { field: 'solution_text'; reason: string; evidence: AiReviewEvidenceDto } | null
  solution_regeneration_required: SolutionRegenerationMarkerDto | null
}

/** 新旧审核结果按实际记录解释，不把历史数学审核或建议重标为已修正。 */
export type AiReviewResultDto = AiReviewCompactResultDto | AiReviewTranscriptionResultDto | AiReviewTranscriptionV4ResultDto | AiReviewTranscriptionV5ResultDto | AiReviewTranscriptionV6ResultDto
  | (Omit<AiReviewTranscriptionV6ResultDto, 'schema_version'> & { schema_version: 'question-ai-review-transcription-v7' })

export interface AiReviewVerificationDto {
  triggered: boolean
  verified: boolean
  reasons: string[]
  failure_code?: string | null
  failure_kind?: string | null
  issues: { code?: string; field?: string; message: string }[]
  model_name?: string | null
  mode?: string | null
  overturned_primary_needs_review?: boolean
  secondary_modified_fields?: string[]
}

/** 只读 AI 审核摘要，不包含原始模型响应、提示词或凭证。 */
export interface AiReviewDto {
  display?: AiReviewDisplay
  schema?: string
  response_schema?: string
  post_repair_verification?: AiReviewVerificationDto | null
  primary_proposed_fields?: string[]
  pending_verification_summary?: string | null
  /** 保留后端未来状态；展示端不能把未知值视为通过。 */
  status?: 'passed' | 'needs_review' | 'failed' | 'stale' | string
  bundle_hash?: string
  input_content_hash?: string
  content_hash?: string
  reviewed_at?: ISODateTime
  candidate_version?: number
  result_version?: number
  issues?: { code?: string; message?: string }[]
  /** v5 服务端修后结论、v4 已修正结果、v3 建议及历史 compact v2；缺省时仍读取 checks/issues。 */
  result?: AiReviewResultDto | null
  model?: {
    binding_id?: string | number
    config_version?: string | number
    purpose?: string | number
    model_name?: string | number
    provider_id?: string | number
    provider_version?: string | number
    process_policy_version?: string | number
  }
  /** 后端兼容旧版简单值；读取方须先判断形状，不推测布尔/数值的含义。 */
  checks?: Partial<Record<AiReviewCheckName, AiReviewCheckDto | string | number | boolean | null>>
}

/** 题目列表的来源试卷摘要，同题可关联多份试卷。 */
export interface QuestionSourceDto {
  paper_id: UUID
  paper_title: string
  source_provider: string
  exam_year?: number | null
  region?: string | null
  school?: string | null
  grade?: string | null
  semester?: string | null
  exam_type?: string | null
}

/** 解析版历史题即使没有留存原图，也能区分于学生版。 */
export interface QuestionSolutionSourcesDto {
  has_zjw_annotated_source: boolean
  items: {
    id: UUID
    paper_id: UUID
    paper_title: string
    source_order: number
    question_no: string | null
  }[]
}

export type TextbookRole = 'primary' | 'supporting' | 'prerequisite'
export type TextbookScope = 'primary' | 'supporting' | 'all'
export type TextbookState = 'unlinked' | 'linked' | 'skipped'
export interface TextbookNode {
  id: string
  parent_id: string | null
  type: 'volume' | 'chapter' | 'section' | 'modeling_group' | 'activity'
  title: string
  sort_order: number
  printed_page: number | null
}
export interface TextbookCatalog {
  catalog_version: string
  nodes: TextbookNode[]
}
export interface TextbookLinkInput {
  node_id: string
  scope_key: string
  role: TextbookRole
  evidence: string
}
export interface TextbookView {
  catalog_version: string
  revision: number
  state: TextbookState
  source: 'manual' | 'ai' | null
  reason: string | null
  links: (TextbookLinkInput & { display_path: string[]; printed_page: number | null })[]
}
export interface TextbookDecision {
  version: number
  catalog_version: string
  revision: number
  action: 'replace' | 'skip'
  links?: TextbookLinkInput[]
  reason?: string
}

/** 题目详情，用于题目列表、详情页与编辑器。 */
export interface QuestionDto {
  merged_from_id?: UUID
  paper_original?: Pick<QuestionDto, 'id' | 'stem_text' | 'options_json' | 'figures' | 'content_provenance' |
    'answer_text' | 'solution_text' | 'analysis_text' | 'key_point_text'>
  textbook?: TextbookView
  content_provenance?: ContentProvenanceDto | null
  id: UUID
  question_number: number
  question_type: QuestionType | string
  /** 英语正式题细题型；非英语或历史未识别题目可为 null/undefined。 */
  english_question_kind?: string | null
  /** 英语阅读理解明确篇别（A/B/C）；缺省或非阅读理解时为 null/undefined。 */
  english_reading_passage?: EnglishReadingPassage | null
  /** 阅读理解/完形填空只读分区；结构缺失或不适用时为 null/undefined。 */
  english_group?: EnglishGroupDto | null
  stem_text: string
  quality_status: QuestionQuality | string
  subject: string | null
  stage: string | null
  grade: string | null
  difficulty_score: number | null
  difficulty_label: string | null
  paper_count: number
  sources?: QuestionSourceDto[]
  version: number
  created_at: ISODateTime
  updated_at: ISODateTime
  options_json?: unknown
  answer_text?: string | null
  analysis_text?: string | null
  solution_text?: string | null
  key_point_text?: string | null
  /** 列表可返回正文是否含非空白字符；不检查配图，缺省表示未知。 */
  has_answer_text?: boolean
  has_solution_text?: boolean
  /** 原文【备注】/【标注】，独立于解析与审核意见；历史响应可能缺失。 */
  notes_text?: string | null
  formulas?: unknown
  figures?: QuestionFigureDto[] | null
  content_fingerprint?: string
  knowledge_points?: unknown
  processing_status?: ProcessingStatus
  /** 单题唯一可确认或按来源卷/题序命中的有效导入 AI 解析；缺失或 null 表示无。 */
  pilot_solution?: PaperPilotSolution | null
}

/** 单题详情的可选来源限定参数；source_order 仅随 paper_id 生效。 */
export interface QuestionDetailParams {
  paper_id?: UUID
  source_order?: number
}

export type ProcessingStatus = 'pending' | 'queued' | 'running' | 'ready' | 'needs_review' | 'failed' | 'stale'
export interface ProcessingSolutionCardDto {
  applied_fields?: string[]
  final_answer?: { text: string; step_ids: string[] } | null
  entry?: string | null
  verification?: string | null
  pitfall?: string | null
  completeness: { status: 'analyzable' | 'missing' | 'needs_review'; reasons: string[]; missing: string[]; conflicts: string[] }
  meaning: { objects: string[]; representations: string[]; variables: string[]; quantifiers: string[]; conditions: string[]; goal: string; fixed_relations: string[]; varying_relations: string[] }
  steps: { id: string; action: string; depends_on: string[]; prerequisites: string[]; evidence_type: 'source' | 'derived'; evidence_refs: string[] }[]
  turning_points: { description: string; step_id: string; evidence_refs: string[] }[]
  uncertainties: string[]
  retrieval_summary: string
  input_missing_fields: string[]
}
export interface ProcessingFeatureCardDto extends ProcessingSolutionCardDto {
  assessment_scope?: MetadataCourseScope
  knowledge: { stable_id: string; name: string; role: 'core' | 'auxiliary' | 'tool'; course_scope: string; evidence_refs: string[] }[]
  methods: { stable_id: string; name: string; course_scope: string; evidence_refs: string[] }[]
  unmapped_concepts: { name: string; evidence_refs: string[] }[]
  course_scope: { applicable: string[]; uncertain: boolean; explanation: string }
}
export interface QuestionProcessingDto {
  requires_preview?: boolean
  question_id: string; version: number; input_hash: string; status: ProcessingStatus
  index_status: 'ready' | 'unavailable'; index_error: string | null; settings_url: string
  dispatch_pending?: boolean
  /** 仅发起人可见，待决定的解答不替代正式 run。 */
  preview_run?: QuestionProcessingDto['run']
  run: {
    id: string; status: ProcessingStatus; input_hash: string; created_at: string; started_at: string | null; finished_at: string | null
    attempts: number; error_code: string | null; error_message: string | null; protocol_version: string; catalog_version: string | null
    mode?: 'solution' | 'full'
    model: { model_name: string; config_version: number; process_policy_version: number; timeout_seconds?: number | null; thinking_level?: string | null } | null
    result: ProcessingFeatureCardDto | ProcessingSolutionCardDto | null
  } | null
}

/** 删除题目的结果：被解除引用的试卷数量与试卷 ID。 */
export interface QuestionDeletionResultDto {
  /** 删除题目时被解除引用的试卷数量。 */
  detached_papers: number
  paper_ids: UUID[]
}

export type QuestionTextStatus = 'present' | 'missing'
export type QuestionMetadataState = 'ai_current' | 'confirmed_current' | 'pending_review' | 'stale' | 'unrecorded'

/** 题目列表的查询条件、排序与分页。 */
export interface QuestionListParams extends LibrarySortParams {
  textbook_node?: string[]
  textbook_scope?: TextbookScope
  textbook_state?: TextbookState
  include_textbook_counts?: boolean
  q?: string
  search_mode?: 'keyword' | 'semantic'
  processing_status?: ProcessingStatus | ''
  subject?: string
  question_type?: QuestionType | string
  english_question_kind?: string
  english_reading_passage?: EnglishReadingPassage
  grade?: string
  semester?: string
  exam_year?: number
  exam_year_max?: number
  region?: string
  school?: string
  exam_type?: string
  quality_status?: QuestionQuality | string
  source_title?: string
  answer_text_status?: QuestionTextStatus
  solution_text_status?: QuestionTextStatus
  knowledge_state?: QuestionMetadataState
  difficulty_state?: QuestionMetadataState
  page?: number
  page_size?: number
}

/** 更新题目的请求体，version 用于并发校验。 */
export interface QuestionPatchDto {
  version: number
  question_type?: QuestionType | string
  stem_text?: string
  options_json?: unknown
  answer_text?: string | null
  analysis_text?: string | null
  solution_text?: string | null
  key_point_text?: string | null
  /** 原文【备注】/【标注】；省略保留原值，null 清空。 */
  notes_text?: string | null
  formulas?: unknown
  figures?: QuestionFigureDto[] | null
  subject?: string | null
  stage?: string | null
  grade?: string | null
  knowledge_points?: unknown
  difficulty_score?: number | null
  difficulty_label?: string | null
}

/** 题目所属来源试卷的条目，用于题目详情页的来源列表。 */
export interface QuestionPaperDto {
  paper_id: UUID
  paper_title: string
  source_order: number
  question_no: string | null
  source_citation: string | null
  exam_year: number | null
  region: string | null
  school?: string | null
  exam_type: string | null
}

/** 题目的重复候选条目，含相似度与判定证据。 */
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

/** 相似题条目：在题目详情上补充相似度与差异说明。 */
export interface SimilarQuestionDto extends QuestionDto {
  similarity: number
  structural_match: boolean
  differences: JsonObject
}

/** 相似题接口的响应，items 为相似题列表。 */
export interface SimilarQuestionsResponse {
  items: SimilarQuestionDto[]
  embedding_version: string | null
}

/** 审核队列的查询条件（审核路径、试卷、题型与分页）。 */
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
  manual_content_required?: boolean
  recognition_review?: RecognitionReviewSummaryDto | null
  content_provenance?: ContentProvenanceDto | null
  ai_review?: AiReviewDto | null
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

/** 批量审核中的单条目标，携带并发校验所需的版本与哈希。 */
export interface ReviewBatchItemDto {
  id: UUID
  version: number
  question_version?: number
  bundle_hash?: string
  content_hash?: string
}

/** 批量审核请求体：动作、目标条目与可选原因/标签。 */
export interface ReviewBatchDto {
  action: 'approve' | 'reject' | 'delete'
  items: ReviewBatchItemDto[]
  reason?: string
  labels?: string[]
}

/** 候选项详情，用于审核工作台的编辑与判定。 */
export interface CandidateDto {
  manual_content_required?: boolean
  recognition_review?: RecognitionReviewSummaryDto | null
  content_provenance?: ContentProvenanceDto | null
  ai_review?: AiReviewDto | null
  id: UUID
  status: string
  /** 英语候选题细题型；非英语或未识别时可为 null/undefined。 */
  english_question_kind?: string | null
  /** 英语阅读理解明确篇别（A/B/C）；仅审核详情返回，缺省不猜测。 */
  english_reading_passage?: EnglishReadingPassage | null
  /** 阅读理解/完形填空只读分区；仅审核详情返回，编辑中或不一致时回退完整原文。 */
  english_group?: EnglishGroupDto | null
  question_type: string
  stem_text: string
  options_json: unknown
  answer_text: string | null
  analysis_text?: string | null
  solution_text: string | null
  key_point_text?: string | null
  /** 原文【备注】/【标注】，独立于解析与审核意见；历史响应可能缺失。 */
  notes_text?: string | null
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
  rejection_reason?: string | null
  regeneration_status?: 'queued' | 'running' | 'failed' | 'completed' | null
  regeneration_error?: string | null
  regenerated_from_id?: UUID | null
  /** 后端判定的单题视觉重解析可用性；历史响应可能缺失。 */
  can_reparse?: boolean
  /** 后端判定的单题未触碰 AI 审核技术故障显式重审可用性；历史响应可能缺失。 */
  can_retry_ai_review?: boolean
}

/** 候选项通过审核后落库的正式题目。 */
export interface ReviewQuestionDto {
  content_provenance?: ContentProvenanceDto | null
  id: UUID
  question_number: number
  question_type: QuestionType | string
  stem_text: string
  options_json: unknown
  answer_text: string | null
  analysis_text?: string | null
  solution_text: string | null
  key_point_text?: string | null
  /** 原文【备注】/【标注】，独立于解析与审核意见；历史响应可能缺失。 */
  notes_text?: string | null
  quality_status: QuestionQuality | string
  version: number
}

/**
 * 单题审核结论：新管线通过后只记录结论，正式题目在整卷定稿时才生成。
 * `formal_question` 为空表示尚未建题（等待整卷其他题目审完）。
 */
export interface ReviewApprovalDto {
  formal_question?: ReviewQuestionDto | null
  candidate_id?: UUID
  status?: string
}

/** 展示稿里的结构化选项条目：保留标签与空文本（纯图选项）。 */
export interface ReviewPresentationOptionEntryDto {
  label: string
  text: string
}

/** 候选项的展示用渲染结果（Markdown 与选项文本）。 */
export interface ReviewPresentationDto {
  markdown: string
  stem_text: string
  /** 旧版选项文本数组：无法表达空文本纯图选项，仅保留兼容。 */
  options: string[]
  /** 结构化选项（含空文本纯图选项）；存在时优先于 options 字符串数组。 */
  option_entries?: ReviewPresentationOptionEntryDto[] | null
  question_type: string
}

/** 审核工作台的完整上下文：候选项、来源试卷、正式题与原文定位。 */
export interface ReviewContextDto {
  candidate: CandidateDto
  paper: {
    id: UUID
    paper_title: string
    subject?: string | null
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

/** 局部更新候选项的请求体，version 用于并发校验。 */
export interface CandidatePatchDto {
  version: number
  question_type?: QuestionType | string
  /** 人工补录的英语笔试细题型；仅在待审核英语题缺失细题型时发送。 */
  english_question_kind?: string
  stem_text?: string
  options_json?: unknown
  answer_text?: string | null
  analysis_text?: string | null
  solution_text?: string | null
  key_point_text?: string | null
  /** 原文【备注】/【标注】；省略保留原值，null 清空。 */
  notes_text?: string | null
  formulas?: unknown
  figures?: Omit<QuestionFigureDto, 'duplicate_origin'>[] | null
  /** MinerU 候选绑定编辑的当前材料摘要；两份都带才与保存时材料核对。 */
  bundle_hash?: string
  content_hash?: string
}

/** 审核动作（通过/关联/驳回）的公共请求体，携带版本与确认哈希。 */
export interface ReviewActionDto {
  version: number
  question_version?: number
  bundle_hash?: string
  content_hash?: string
  reason?: string
  labels?: string[]
}

/** 原文对照中的单个材料片段：页码、矩形与图像路径。 */
export interface SourceComparisonPartDto {
  part_id: string
  role: string | null
  page_no: number | null
  rect: number[] | null
  image_sha256: string | null
  image_path: string
  page_preview_path?: string
}

/** 原文对照中的配图资源引用。 */
export interface SourceFigureAssetDto {
  figure_id: string | null
  source_part_id: string | null
  artifact_id: string | null
  sha256: string | null
  path: string | null
}

/** 候选项的原文对照数据，用于审核工作台的来源材料视图。 */
export interface SourceComparisonDto {
  source_type?: 'pdf_region' | 'zjw_question' | 'pdf_manual'
  candidate_id: UUID
  job_id?: UUID | null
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

/** 为候选项手工补充配图的请求体。 */
export interface FigureSupplementDto {
  version: number
  source_part_id: string
  rect: [number, number, number, number]
  reason: string
  bundle_hash: string
}

/** 补充配图后返回的新产物信息。 */
export interface FigureSupplementResultDto {
  artifact_id: UUID
  path: string
  sha256: string
  content_hash: string | null
  bundle_hash: string
  version: number
}

/** 全局审核策略配置，用于设置页的审核策略表单。 */
export interface ReviewPolicyDto {
  version: number
  auto_approve_enabled: boolean
  auto_approve_min_confidence: number
  provisional_min_confidence: number
  random_sample_rate: number
  duplicate_detection_enabled: boolean
  similar_candidate_threshold: number
  auto_duplicate_threshold: number
}

export type ZjwInteractiveLoginStatus =
  | 'idle'
  | 'running'
  | 'succeeded'
  | 'cancelled'
  | 'timeout'
  | 'failed'

/** 本机组卷网账密录入请求体；仅发送至后端受保护文件，不在界面或响应中回显。 */
export interface ZjwCredentialsUpsertDto {
  username: string
  password: string
}

/** 组卷网本地登录态的安全投影。 */
export interface ZjwSessionDto {
  configured: boolean
  owner_matches: boolean
  status: 'unconfigured' | 'pending' | 'valid' | 'expired' | 'restricted'
  reason: string | null
  checked_at: string | null
  refreshed_at: string | null
  cookie_updated_at: string | null
  login_command: string
  auto_check_enabled: boolean
  auto_renew_enabled: boolean
  credentials_configured: boolean
  renew_attempted_at: string | null
  auth_expires_at?: string | null
  maintenance?: {
    health: 'disabled' | 'unknown' | 'healthy' | 'overdue' | 'error'
    last_background_at: string | null
    next_scheduled_at: string | null
    history: Array<{
      at: string
      action: 'check' | 'renew' | 'login'
      source: 'manual' | 'scheduled' | 'startup' | 'wake' | 'login' | 'renew' | 'update'
      outcome: 'valid' | 'expired' | 'pending' | 'restricted' | 'failed' | 'cancelled' | 'timeout' | 'skipped'
      reason: string | null
    }>
  } | null
  interactive_login_status?: ZjwInteractiveLoginStatus
  interactive_login_reason?: string | null
  interactive_login_started_at?: string | null
  interactive_login_finished_at?: string | null
}

export type ZjwSolutionBackfillCircuitState = 'closed' | 'open_rate_limited' | 'open_auth_required'

export interface ZjwSolutionBackfillBacklogDto {
  total_questions: number
  total_papers: number
  rate_limited_questions: number
  student_questions: number
}

export interface ZjwSolutionBackfillRunDto {
  id: string
  candidate_id: string
  import_job_id: string
  paper_title: string
  question_no: string | null
  question_key: string
  status: 'running' | 'succeeded' | 'rate_limited' | 'auth_required' | 'failed' | 'skipped'
  error_code: string | null
  error_message: string | null
  counted_against_quota: boolean
  started_at: string | null
  finished_at: string | null
}

export interface ZjwSolutionBackfillStatusDto {
  enabled: boolean
  daily_limit: number
  min_interval_seconds: number
  max_interval_seconds: number
  cooldown_hours: number
  circuit_state: ZjwSolutionBackfillCircuitState
  circuit_opened_at: string | null
  circuit_until: string | null
  circuit_reason: string | null
  last_fetch_at: string | null
  updated_at: string | null
  today_quota_date: string
  today_used: number
  today_succeeded: number
  today_failed: number
  backlog: ZjwSolutionBackfillBacklogDto
  recent_runs: ZjwSolutionBackfillRunDto[]
}

export interface ZjwSolutionBackfillConfigPatchDto {
  enabled?: boolean
  daily_limit?: number
  min_interval_seconds?: number
  max_interval_seconds?: number
  cooldown_hours?: number
}

export interface ZjwSolutionBackfillRunOnceDto {
  result: {
    executed?: boolean
    status?: string
    reason?: string
    message?: string
    paper_title?: string
    question_no?: string | null
    ai_review_status?: string
    candidate_status?: string
  }
  status: ZjwSolutionBackfillStatusDto
}

export interface ZjwImportConcurrencyDto {
  max_concurrency: number
  min_concurrency: number
  max_allowed_concurrency: number
  default_concurrency: number
  active_running_count: number
  active_queued_count: number
  updated_at: ISODateTime | null
}

export interface ZjwImportConcurrencyUpdateDto {
  max_concurrency: number
}

/** 模型服务商的接口协议风格，决定请求体与鉴权方式。 */
export type ProviderApiStyle = 'chat_completions' | 'responses' | 'anthropic_messages' | 'google_generative_ai'

/** 模型支持的思考（推理）强度档位。 */
export type ThinkingLevel = 'off' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'

/** 服务商下的单个模型配置与能力标记，用于设置页的模型选择。 */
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
}

/** 模型服务商配置（含密钥掩码与连接状态），用于设置页的服务商列表。 */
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

/** 提交服务商配置时的模型条目，source 可省略。 */
export interface ModelProviderModelInputDto extends Omit<ModelProviderModelDto, 'source'> {
  source?: 'remote' | 'custom' | 'legacy'
}

/** 新建模型服务商的请求体。 */
export interface ModelProviderCreateDto {
  name: string
  provider_type?: string
  api_url: string
  api_key: string
  enabled?: boolean
  api_style?: ProviderApiStyle
  headers?: Record<string, string>
  models: ModelProviderModelInputDto[]
}

/** 用草稿配置探测服务商连通性的请求体。 */
export interface ModelProviderProbeRequestDto {
  api_url: string
  api_key?: string
  confirm_reuse_api_key?: boolean
  model_name: string
  probe_kind?: 'embedding' | 'chat'
  api_style?: ProviderApiStyle
  headers?: Record<string, string>
  provider_id?: string
}

/** 保存前草稿探测的结果：状态、耗时、探测类型、期望与实际向量维度及失败原因。 */
export interface ModelProviderProbeDto {
  probe_kind?: 'embedding' | 'chat'
  status: string
  latency_ms: number
  tested_at: ISODateTime
  expected_dimension: number
  response_dimension: number | null
  response_model: string | null
  failure_reason: string | null
}

/** 拉取服务商可用模型列表的请求体，可复用已保存服务商的密钥。 */
export interface ModelProviderModelDiscoveryRequestDto {
  api_url: string
  api_key?: string
  confirm_reuse_api_key?: boolean
  api_style?: ProviderApiStyle
  headers?: Record<string, string>
  provider_id?: string
}

/** 模型发现结果中的单个模型，额外带上游归属方。 */
export interface ModelProviderModelItemDto extends Omit<
  ModelProviderModelDto,
  'context_window' | 'max_output_tokens' | 'supports_chat' | 'supports_embeddings' | 'thinking_levels' | 'default_thinking_level' | 'supports_reasoning'
> {
  context_window?: number | null
  max_output_tokens?: number | null
  thinking_levels?: ThinkingLevel[] | null
  default_thinking_level?: ThinkingLevel | null
  supports_reasoning?: boolean | null
  supports_chat?: boolean | null
  supports_embeddings?: boolean | null
  owned_by: string | null
}

/** 模型发现或读取接口的响应：模型清单与截断标记。 */
export interface ModelProviderModelsDto {
  status: 'success' | 'failed'
  latency_ms: number
  fetched_at: ISODateTime
  models: ModelProviderModelItemDto[]
  truncated: boolean
  failure_reason: string | null
}

/** 更新服务商配置的请求体，version 用于并发校验。 */
export interface ModelProviderUpdateDto {
  version: number
  name?: string
  api_url?: string
  api_key?: string
  replace_api_key?: boolean
  confirm_replace_api_key?: boolean
  confirm_reuse_api_key?: boolean
  api_style?: ProviderApiStyle
  headers?: Record<string, string>
  models?: ModelProviderModelInputDto[]
  clear_headers?: boolean
}

/** 服务商连通性测试结果：耗时、命中用途与实际测试的模型。 */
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

/** 向量用途绑定的参数集，与后端 EmbeddingParameters 契约对应。 */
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

/** 切题用途绑定的参数集，与后端 QuestionSplitParameters 契约对应。 */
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

/** 元数据用途沿用 chat 参数，但固定结构化输出与独立提示词版本。 */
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
  fallback?: ModelBindingFallbackDto | null
}

/** 对话绑定的已审批备用降级模型摘要。 */
export interface ModelBindingFallbackDto {
  binding_id: UUID
  provider_id: UUID
  provider_name: string
  model_name: string
  approved_at: ISODateTime
}

export type ChatBindingPurpose =
  | 'question_extract_vision'
  | 'question_review'
  | 'question_secondary_review'
  | 'question_solution_generation'
  | 'english_collocation_grading'
export type ModelBindingRole = ChatBindingPurpose | 'question_embedding'

/** 按用途聚合的绑定视图：生效/就绪/草稿版本与向量重建进度。 */
export interface ModelBindingPurposeDto {
  purpose: string
  active: ModelBindingDto | null
  ready: ModelBindingDto | null
  draft: ModelBindingDto | null
  versions: ModelBindingDto[]
  latest_rebuild: EmbeddingRebuildDto | null
}

/** 向量重建任务的进度快照。 */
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

/** 启用绑定的结果，可能附带待完成的向量重建任务。 */
export interface ActivateBindingDto {
  confirmation_question_count?: number
  binding_id: UUID
  activated: boolean
  rebuild: EmbeddingRebuildDto | null
}

/** 用途独立的流程预算；与模型绑定版本无关，保存采用部分更新。 */
export interface ProcessPolicyDto {
  purpose: string
  version: number
  parameters: Record<string, number | string | boolean>
  editable_fields: string[]
  fixed_parameters: Record<string, number | string | boolean>
  initialization_source: string
  created_at: string
}

export interface ProcessPolicyUpdateDto {
  version: number
  parameters: Record<string, number | string | boolean>
}

/** 后端白名单脱敏投影；历史缺失项不得用当前设置补造。 */
export interface ExecutionConfigSummary {
  schema: 'execution-config-v1'
  complete: boolean
  source: 'recorded' | 'legacy'
  values: Array<{ key: string; label: string; value: string; source: string }>
  warnings: string[]
}

export interface ReprocessConfigDto {
  original: ExecutionConfigSummary
  current: ExecutionConfigSummary | null
  current_error: string | null
  can_inherit: boolean
  inherit_reason: string | null
}

export type ModelUsageWindow = 'today' | '7d' | '30d' | 'all'

/** 导入任务列表的排序方式。 */
export type ModelUsageSort = 'recent' | 'tokens' | 'cost'

/** 趋势分桶粒度：跨度超过 60 天的“全部”按月，其余按天。 */
export type ModelUsageGranularity = 'day' | 'month'

/** 用量总计：调用次数、输入/输出 token 与费用。 */
export interface ModelUsageTotalsDto {
  calls: number
  priced_calls: number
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
  /** 与逐次调用共用的业务用途展示名。 */
  label: string
}

/** 按模型汇总的用量与已有费用记录。 */
export interface ModelUsageRateDto {
  canonical_model: string
  source_name: string
  source_url: string
  currency: 'CNY' | 'USD'
  input_price: string
  output_price: string
  cny_per_unit: string
  fx_date: string | null
  catalog_date: string
  tier_note: string | null
}

export interface ModelUsageModelDto {
  rate: ModelUsageRateDto | null
  provider_id: UUID | null
  provider_model_id: UUID | null
  provider_name: string
  model: string
  calls: number
  priced_calls: number
  total_tokens: number
  cost_micros: number | null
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

/** 导入或元数据 run 的用量汇总；元数据标题含题号，task_id 为 run ID。 */
export interface ModelUsageTaskDto {
  task_id: UUID
  title: string
  task_kind: 'import' | 'metadata' | 'processing' | null
  task_exists: boolean
  status: string | null
  calls: number
  priced_calls: number
  failed_calls: number
  unknown_usage_calls: number
  input_tokens: number
  output_tokens: number
  total_tokens: number
  cost_micros: number | null
  first_call_at: ISODateTime | null
  last_call_at: ISODateTime | null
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
  cost_catalog_date: string | null
  cost_status: 'known' | 'missing_usage' | 'missing_breakdown' | 'missing_input' | 'missing_output' | 'missing_rate' | 'unavailable'
  trace_id: string | null
  total_tokens: number | null
  fallback_reason: string | null
  attempt_id: UUID
  logical_call_id: UUID
  created_at: ISODateTime
  purpose: string
  /** 与逐次调用共用的业务用途展示名。 */
  label: string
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

export interface ModelCallPageDto {
  total: number
  page: number
  page_size: number
  items: Array<ModelUsageCallDto & { task_id: UUID | null; provider_id: UUID | null; operation: string }>
}
