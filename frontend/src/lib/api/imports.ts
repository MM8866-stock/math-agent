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
  // 100MB 上限文件允许慢速上传，但仍保留有限兜底，避免请求永久悬挂。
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
  severity: 'warning' | 'error'
  block_id: string
  page_no: number
  rect: number[]
  question_keys: string[]
  token: string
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
export async function getImportRegions(jobId: string) {
  const { data } = await api.get<RegionDetailDto>(`/imports/${jobId}/regions`)
  return data
}

export async function confirmImportRegions(
  jobId: string,
  expectedRevision: number,
  acceptedWarnings: string[],
) {
  const { data } = await api.post<{ confirmed: boolean; dispatched: boolean; revision: number }>(
    `/imports/${jobId}/regions/confirm`,
    { expected_revision: expectedRevision, accepted_warnings: acceptedWarnings },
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

export interface RecognitionOptionsDto {
  layout: { available: boolean; reason: string | null; model_name: string | null; shared: boolean }
  modes: RecognitionModeOptionDto[]
  default_mode: 'vision_llm' | 'mineru_llm' | null
  mineru_region?: MineruRegionOptionDto
}

export async function getRecognitionOptions() {
  const { data } = await api.get<RecognitionOptionsDto>('/imports/recognition-options')
  return data
}
