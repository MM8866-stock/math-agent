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
