// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/imports.ts）。

import { api, definedParams } from './client'
import type {
  DeletionSummaryDto,
  FileImportDto,
  ImportJobDto,
  ImportListParams,
  LocalPdfMetadata,
  PaginatedResponse,
  ReprocessImportRequest,
  ZjwBatchDto,
  ZjwBatchListDto,
  ZjwBatchRequest,
} from './types'


const PDF_UPLOAD_TIMEOUT_MS = 15 * 60 * 1000


export async function listImports(params: ImportListParams = {}) {
  const { data } = await api.get<PaginatedResponse<ImportJobDto>>('/imports', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

export async function getImport(jobId: string) {
  const { data } = await api.get<ImportJobDto>(`/imports/${jobId}`)
  return data
}

export async function cancelImport(jobId: string) {
  const { data } = await api.post<ImportJobDto>(`/imports/${jobId}/cancel`)
  return data
}

export async function retryImport(jobId: string) {
  const { data } = await api.post<ImportJobDto>(`/imports/${jobId}/retry`)
  return data
}

export async function reprocessImport(jobId: string, payload: ReprocessImportRequest) {
  const { data } = await api.post<ImportJobDto>(`/imports/${jobId}/reprocess`, payload)
  return data
}

export async function deleteImport(jobId: string) {
  const { data } = await api.delete<DeletionSummaryDto>(`/imports/${jobId}`)
  return data
}

export async function deleteImportResult(jobId: string) {
  const { data } = await api.delete<DeletionSummaryDto>(`/import-jobs/${jobId}/result`)
  return data
}

export async function uploadPdf(
  file: File,
  metadata: LocalPdfMetadata = {},
  options: {
    onUploadProgress?: (progressEvent: {
      loaded: number
      total?: number
      progress?: number
    }) => void
    signal?: AbortSignal
  } = {},
) {
  const form = new FormData()
  form.append('file', file)
  Object.entries(metadata).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') {
      form.append(key, String(value))
    }
  })
  // 上传后还需执行容量/页面预检；在后端接纳前不视为创建成功。
  const { data } = await api.post<FileImportDto>('/imports/file', form, {
    timeout: PDF_UPLOAD_TIMEOUT_MS,
    onUploadProgress: options.onUploadProgress,
    signal: options.signal,
  })
  return data
}

export async function createZjwBatch(payload: ZjwBatchRequest) {
  const { data } = await api.post<ZjwBatchDto>('/imports/zjw-batches', {
    subject: 'math',
    auto_paginate: true,
    ...payload,
  })
  return data
}

export async function getZjwBatch(batchId: string) {
  const { data } = await api.get<ZjwBatchDto>(`/imports/batches/${batchId}`)
  return data
}

export async function cancelZjwDiscovery(batchId: string) {
  const { data } = await api.post<ZjwBatchDto>(
    `/imports/batches/${batchId}/cancel-discovery`,
  )
  return data
}

export async function listZjwBatches(params: { page?: number; page_size?: number } = {}) {
  const { data } = await api.get<ZjwBatchListDto>('/imports/batches', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

export async function startZjwBatch(id: string) {
  const { data } = await api.post<ZjwBatchDto>(`/imports/batches/${id}/start`)
  return data
}

export async function resumeZjwBatch(id: string) {
  const { data } = await api.post<ZjwBatchDto>(`/imports/batches/${id}/resume`)
  return data
}

export async function cancelZjwBatchExecution(id: string) {
  const { data } = await api.post<ZjwBatchDto>(`/imports/batches/${id}/cancel-execution`)
  return data
}

export async function retryZjwBatchItem(itemId: string) {
  const { data } = await api.post<ZjwBatchDto>(`/imports/batch-items/${itemId}/retry`)
  return data
}

export interface SplitOptionsDto {
  analyzer: {
    provider_name: string
    model_name: string
    config_version: number
    generation?: number
    fallback_provider_name?: string
    fallback_model_name?: string
  } | null
  limits: { job_units: number; batch_units: number; max_windows: number } | null
  strategies: Array<{ value: string; available: boolean }>
}

export interface SplitSelectionRequest {
  split_strategy: 'rule' | 'llm'
  llm_cost_acknowledged?: boolean
  expected_analyzer_generation?: number
}

export async function getSplitOptions() {
  const { data } = await api.get<SplitOptionsDto>('/imports/split-options')
  return data
}

export interface RegionQuestionDto {
  question_key: string
  source_order: number
  question_no: string | null
  confidence: number
  valid: boolean
  errors: string[]
  warnings: string[]
  /** 人工是否已核对过这道题；核对过的低置信题不再要求二次确认。 */
  reviewed: boolean
  parts: Array<{ page_no: number; rect: number[]; role: string }>
  preview_urls: string[]
}

export interface RegionDiagnosticDto {
  code: string
  severity: 'info' | 'warning' | 'error'
  block_id: string
  page_no?: number | null
  rect?: number[] | null
  question_keys?: string[]
  token?: string
}

export interface RegionDetailDto {
  job_id: string
  /** 旧响应缺省为 v1；不得将显式 v2 降级提交。 */
  schema_version?: string
  revision: number
  confirmed_revision: number | null
  recognition_mode: string | null
  status: string
  /** 区域来源：vision_labels / text_labels / text_anchor_rules / text_llm_blocks / vision_llm / injected_locator。 */
  route: string | null
  /** 没用图片定位时的原因；为空表示按 route 走的那条路成功。 */
  route_reason: string | null
  /** 实际使用的标签、规则归属和待核对内容摘要。 */
  route_note: string | null
  crop_profile?: string
  page_count?: number | null
  layout_stats?: Record<string, unknown>
  diagnostics?: RegionDiagnosticDto[]
  questions: RegionQuestionDto[]
  errors: Array<{ question_key: string; code: string }>
  low_confidence: string[]
}

export type RegionPartRole = 'question' | 'continuation' | 'answer' | 'solution' | 'figure' | 'table' | 'material'
export type RegionLinkStatus = 'linked' | 'source_absent' | 'not_selected' | 'unresolved'
export type RegionOwnerType = 'question' | 'shared_material' | 'excluded' | 'unresolved'

export interface RegionPartV2Dto {
  part_id: string
  page_no: number
  rect: number[]
  role: RegionPartRole
  block_ids: string[]
  source: 'blocks' | 'manual_region' | 'manual_override' | 'shared_material'
  column: number
  material_key?: string
  shared_part_id?: string
  reason?: string
  replaces_block_ids?: string[]
}

export interface RegionQuestionV2Dto extends RegionQuestionDto {
  section_key: string | null
  shared_material_keys: string[]
  answer_status: RegionLinkStatus
  solution_status: RegionLinkStatus
  parts: RegionPartV2Dto[]
  draft_bundle_hash?: string | null
  pdf_url?: string | null
}

export interface RegionSharedMaterialDto {
  material_key: string
  question_keys: string[]
  parts: RegionPartV2Dto[]
}

export interface RegionManualDto {
  manual_id: string
  page_no: number
  rect: number[]
  question_key?: string
  owner_type: 'question' | 'shared_material'
  owner_key: string
  role: RegionPartRole
  reason: string
  replaces_block_ids?: string[]
}

export interface RegionBlockOverrideDto {
  block_id: string
  rect?: number[]
  owner_type?: RegionOwnerType | null
  owner_key?: string | null
  role?: string | null
  disposition?: string | null
  reason?: string | null
  suppressed?: boolean
}

export interface RegionBlockDto {
  id: string
  page_no: number
  rect: number[]
  kind: string
  text?: string
  column?: number
  reading_order?: number
  label_input?: boolean
  reason_code?: string
}

export interface RegionPartEvidenceDto {
  part_id: string
  question_key: string
  page_no: number
  role: string
  rect: number[]
  content_rect?: number[]
  padded_rect?: number[]
  block_ids: string[]
  shrink_reason?: string | null
}

export interface RegionManifestV2Dto {
  schema_version: 'question-regions-v2'
  questions: RegionQuestionV2Dto[]
  shared_materials: RegionSharedMaterialDto[]
  manual_regions: RegionManualDto[]
  block_overrides: RegionBlockOverrideDto[]
}

export interface RegionDetailV2Dto extends RegionDetailDto, RegionManifestV2Dto {
  schema_version: 'question-regions-v2'
  pipeline_version: 'mineru-region-v1'
  questions: RegionQuestionV2Dto[]
  evidence_hash: string
  page_count: number
  pages: Array<{ page_no: number; width?: number | null; height?: number | null }>
  coverage_pages: number[]
  blocks: RegionBlockDto[]
  diagnostics: RegionDiagnosticDto[]
  hard_errors: RegionDiagnosticDto[]
  warning_tokens: string[]
  part_evidence: RegionPartEvidenceDto[]
  draft_bundle_hashes: Record<string, string | null>
  bundle_confirmation: {
    active: boolean
    confirmed_revision: number | null
    questions: Record<string, { bundle_hash: string | null; region_revision: number | null }>
  }
}

export function isRegionDetailV2(detail: RegionDetailDto): detail is RegionDetailV2Dto {
  return detail.schema_version === 'question-regions-v2'
}

export interface RegionConfirmationEvidence {
  evidence_hash: string
  page_reviewed: true | number[]
  accepted_warning_reasons: Record<string, string>
  bundle_hashes: Record<string, string>
}

export interface RegionConfirmationOptions {
  confirmation_mode?: 'individual' | 'bulk'
}


export async function saveImportRegions(
  jobId: string,
  expectedRevision: number,
  manifest: Record<string, unknown>,
) {
  const { data } = await api.put<RegionDetailDto>(`/imports/${jobId}/regions`, {
    expected_revision: expectedRevision,
    manifest,
  })
  return data
}
export async function getImportRegions(jobId: string, signal?: AbortSignal) {
  const { data } = await api.get<RegionDetailDto>(`/imports/${jobId}/regions`, { signal })
  return data
}

export async function confirmImportRegions(
  jobId: string,
  expectedRevision: number,
  acceptedWarnings: string[],
  evidence?: RegionConfirmationEvidence,
  options: RegionConfirmationOptions = {},
) {
  const { data } = await api.post<{ confirmed: boolean; dispatched: boolean; revision: number }>(
    `/imports/${jobId}/regions/confirm`,
    {
      expected_revision: expectedRevision,
      accepted_warnings: acceptedWarnings,
      ...evidence,
      ...options,
    },
  )
  return data
}

export async function getImportPagePreview(jobId: string, pageNo: number, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(`/imports/${jobId}/pages/${pageNo}/preview`, {
    responseType: 'blob',
    signal,
  })
  return data
}

/** 保存版本的逐题裁剪预览（按片段序号）；bundle_hash 与 revision 不匹配时服务端返回冲突。 */
export async function getImportRegionPreview(jobId: string, questionKey: string, part: number, bundleHash: string, revision: number, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(`/imports/${encodeURIComponent(jobId)}/regions/${encodeURIComponent(questionKey)}/preview`, {
    params: definedParams({ part, revision, bundle_hash: bundleHash }), responseType: 'blob', signal,
  })
  return data
}

export async function reopenImportRegions(jobId: string, expectedRevision: number) {
  const { data } = await api.post<RegionDetailDto>(`/imports/${jobId}/regions/reopen`, { expected_revision: expectedRevision })
  return data
}

export async function getImportBundlePdf(jobId: string, questionKey: string, bundleHash: string, revision?: number, signal?: AbortSignal) {
  return getBundleAsset(jobId, questionKey, 'pdf', bundleHash, revision, signal)
}

export async function getImportBundleImage(jobId: string, questionKey: string, partId: string, bundleHash: string, revision?: number, signal?: AbortSignal) {
  return getBundleAsset(jobId, questionKey, `images/${encodeURIComponent(partId)}`, bundleHash, revision, signal)
}

export async function getImportBundleFigure(jobId: string, questionKey: string, figureId: string, bundleHash: string, revision?: number, signal?: AbortSignal) {
  return getBundleAsset(jobId, questionKey, `figures/${encodeURIComponent(figureId)}`, bundleHash, revision, signal)
}

async function getBundleAsset(jobId: string, questionKey: string, resource: string, bundleHash: string, revision?: number, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(`/imports/${encodeURIComponent(jobId)}/bundles/${encodeURIComponent(questionKey)}/${resource}`, {
    params: definedParams({ bundle_hash: bundleHash, revision }), responseType: 'blob', signal,
  })
  return data
}


export interface RecognitionModeOptionDto {
  value: 'vision_llm' | 'mineru_llm'
  label: string
  available: boolean
  reason: string | null
  model_name: string | null
  shared: boolean
}

export interface MineruRegionOptionDto {
  pipeline_version: 'mineru-region-v1'
  recognition_mode: 'vision_llm'
  review_policy: 'two-human-gates-v1'
  enabled: boolean
  configured: boolean
  available: boolean
  reason: string | null
}

export interface PdfUploadLimitsDto {
  max_file_bytes: number
  max_pages: number
  max_render_pixels: number
  crop_dpi: number
  page_preview_dpi: number
  max_asset_bytes: number
  max_question_image_bytes: number
  max_questions: number
  max_layout_blocks: number
  max_layout_input_chars: number
}

export interface RecognitionOptionsDto {
  layout: { available: boolean; reason: string | null; model_name: string | null; shared: boolean }
  modes: RecognitionModeOptionDto[]
  default_mode: 'vision_llm' | 'mineru_llm' | null
  mineru_region?: MineruRegionOptionDto
  zjw_question?: {
    pipeline_version: 'zjw-question-llm-v1'
    recognition_mode: 'vision_llm'
    available: boolean
    reason: string | null
    model_name: string | null
    cookie_available: boolean
  }
  pdf_upload_limits?: PdfUploadLimitsDto
  /** 临时双路识别对照开关状态；缺省表示后端未提供该字段。 */
  recognition_evaluation?: {
    enabled: boolean
    available: boolean
    reason: string | null
    a_model_name: string | null
    b_model_name: string | null
  }
}

export async function getRecognitionOptions() {
  const { data } = await api.get<RecognitionOptionsDto>('/imports/recognition-options')
  return data
}


export type RecognitionEvaluationVerdict = 'pending' | 'a_better' | 'b_better' | 'equal' | 'both_wrong'

export interface RecognitionEvaluationAssetDto {
  part_id?: string
  role?: string | null
  asset_key: string
  artifact_id?: string | null
  name?: string
  url: string | null
}

export interface RecognitionEvaluationResultDto {
  stem_markdown: string
  options: Array<{ label: string; text: string }>
  answer: string
  solution: string
  formulas: string[]
}

export interface RecognitionEvaluationSideDto {
  status: 'succeeded' | 'failed'
  /** 本地可观测耗时；进程中断没测到的留空。 */
  seconds: number | null
  mineru_seconds?: number | null
  llm_seconds?: number | null
  result: RecognitionEvaluationResultDto | null
  markdown?: string | null
  markdown_images?: RecognitionEvaluationAssetDto[]
  error: { code: string; message: string } | null
}

export interface RecognitionEvaluationQuestionDto {
  question_key: string
  source_order: number | null
  question_no: string | null
  parts: Array<{ part_id: string; role?: string | null; page_no?: number | null }>
  images: RecognitionEvaluationAssetDto[]
  a: RecognitionEvaluationSideDto | null
  b: RecognitionEvaluationSideDto | null
  evaluation: { verdict: RecognitionEvaluationVerdict; note: string }
}

export interface RecognitionEvaluationSummaryDto {
  question_count: number
  a_succeeded: number
  a_failed: number
  b_succeeded: number
  b_failed: number
  a_seconds_total: number | null
  b_seconds_total: number | null
  b_mineru_seconds_total: number | null
  b_llm_seconds_total: number | null
  shared_prep_seconds: number | null
  document_wait_seconds: number | null
  evaluated: number
  pending_evaluation: number
}

export interface RecognitionEvaluationDto {
  job_id: string
  paper_id: string
  paper_title: string | null
  status: string
  source: 'pdf' | 'zjw' | null
  source_edition: string | null
  shared_prep_seconds: number | null
  document_wait_seconds: number | null
  summary: RecognitionEvaluationSummaryDto
  questions: RecognitionEvaluationQuestionDto[]
}

export async function getRecognitionEvaluation(jobId: string, signal?: AbortSignal) {
  const { data } = await api.get<RecognitionEvaluationDto>(
    `/imports/${encodeURIComponent(jobId)}/recognition-evaluation`,
    { signal },
  )
  return data
}

export async function saveRecognitionEvaluation(
  jobId: string,
  questionKey: string,
  payload: { verdict: RecognitionEvaluationVerdict; note: string },
) {
  const { data } = await api.put<RecognitionEvaluationQuestionDto>(
    `/imports/${encodeURIComponent(jobId)}/recognition-evaluation/${encodeURIComponent(questionKey)}/evaluation`,
    payload,
  )
  return data
}

export const RECOGNITION_EVALUATION_VERDICTS: Array<{ value: RecognitionEvaluationVerdict; label: string }> = [
  { value: 'pending', label: '未核对' },
  { value: 'a_better', label: 'A 更好' },
  { value: 'b_better', label: 'B 更好' },
  { value: 'equal', label: '相当' },
  { value: 'both_wrong', label: '两者都错' },
]
