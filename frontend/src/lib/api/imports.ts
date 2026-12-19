// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/imports.ts）。
/**
 * 模块职责：导入任务、区域清单与识别对照的接口封装。
 */

import { api, definedParams } from './client'
import type {
  DeletionSummaryDto,
  ExecutionConfigSummary,
  ReprocessConfigDto,
  FileImportDto,
  ImportJobDto,
  ImportListParams,
  ImportListResponseDto,
  ImportWorkflowDto,
  RecoverImportRegionsRequest,
  LocalPdfMetadata,
  ReprocessImportRequest,
  WorkbenchCountsDto,
  ZjwBatchDto,
  ZjwBatchListDto,
  ZjwBatchRequest,
} from './types'


const PDF_UPLOAD_TIMEOUT_MS = 15 * 60 * 1000


/** 分页查询导入任务列表，默认第 1 页 20 条。 */
export async function listImports(params: ImportListParams = {}) {
  const { data } = await api.get<ImportListResponseDto>('/imports', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

/** 获取当前用户可见的全局待办角标计数。 */
export async function getWorkbenchCounts(signal?: AbortSignal) {
  const { data } = await api.get<WorkbenchCountsDto>('/imports/workbench-counts', { signal })
  return data
}

/** 获取单个导入任务详情。 */
export async function getImport(jobId: string) {
  const { data } = await api.get<ImportJobDto>(`/imports/${jobId}`)
  return data
}

/** 仅返回脱敏的实际执行配置，不读取原始快照/凭据/正文。 */
export async function getImportExecutionConfig(jobId: string) {
  const { data } = await api.get<ExecutionConfigSummary>(`/imports/${jobId}/execution-config`)
  return data
}

/** 当前目标流程的只读重处理预览；失败时调用方必须禁止提交。 */
export async function getReprocessConfig(jobId: string, params: Pick<ReprocessImportRequest, 'mode' | 'pipeline_version'>) {
  const { data } = await api.get<ReprocessConfigDto>(`/imports/${jobId}/reprocess-config`, { params: definedParams(params) })
  return data
}

/** 取消导入任务，返回最新任务状态。 */
export async function cancelImport(jobId: string) {
  const { data } = await api.post<ImportJobDto>(`/imports/${jobId}/cancel`)
  return data
}

/** 重试失败的导入任务，返回新任务。 */
export async function retryImport(jobId: string) {
  const { data } = await api.post<ImportJobDto>(`/imports/${jobId}/retry`)
  return data
}

/** 仅重审技术失败题；同一次操作的 operationId 必须在请求重提交时复用。 */
export async function retryImportAiReview(jobId: string, operationId: string) {
  const { data } = await api.post<ImportJobDto>(`/imports/${jobId}/ai-review/retry`, {
    operation_id: operationId,
  })
  return data
}

/** 按模式重新解析或重新切题，返回新任务。 */
export async function reprocessImport(jobId: string, payload: ReprocessImportRequest) {
  const { data } = await api.post<ImportJobDto>(`/imports/${jobId}/reprocess`, payload)
  return data
}

/** 删除导入任务，返回删除统计。 */
export async function deleteImport(jobId: string) {
  const { data } = await api.delete<DeletionSummaryDto>(`/imports/${jobId}`)
  return data
}

/** 只删除导入任务已产出的结果，保留任务记录。 */
export async function deleteImportResult(jobId: string) {
  const { data } = await api.delete<DeletionSummaryDto>(`/import-jobs/${jobId}/result`)
  return data
}

/** 上传 PDF 并发起导入；上传与预检都完成才算创建成功，超时放宽到 15 分钟。 */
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

/** 创建组卷网采集批次；默认数学学科并开启自动翻页。 */
export async function createZjwBatch(payload: ZjwBatchRequest) {
  const body: ZjwBatchRequest = {
    subject: 'math',
    auto_paginate: true,
    ...payload,
  }
  if (!body.grade) {
    delete body.grade
  }
  if (body.metadata_course_scope === undefined) {
    delete body.metadata_course_scope
  }
  const { data } = await api.post<ZjwBatchDto>('/imports/zjw-batches', body)
  return data
}

/** 查询组卷网采集批次进度。 */
export async function getZjwBatch(batchId: string) {
  const { data } = await api.get<ZjwBatchDto>(`/imports/batches/${batchId}`)
  return data
}

export interface BatchConfigRefreshPreview {
  version: number
  eligible_count: number
  include_failed: boolean
  failed_count: number
  original: ExecutionConfigSummary
  current: ExecutionConfigSummary | null
  current_error: string | null
  confirmation_token: string | null
}

/** 只读预览未开始条目的配置变化，不发起模型调用。 */
export async function previewZjwBatchConfigRefresh(id: string, includeFailed = false) {
  const { data } = await api.get<BatchConfigRefreshPreview>(`/imports/batches/${id}/execution-config-refresh`, {
    params: includeFailed ? { include_failed: true } : undefined,
  })
  return data
}

/** 仅保存明确确认的配置，不开始或继续执行批次。 */
export async function refreshZjwBatchConfig(id: string, preview: BatchConfigRefreshPreview) {
  const { data } = await api.post<ZjwBatchDto>(`/imports/batches/${id}/execution-config-refresh`, {
    version: preview.version,
    confirmation_token: preview.confirmation_token,
    include_failed: preview.include_failed,
  })
  return data
}

/** 取消组卷网自动采集，返回最新批次状态。 */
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

export interface ZjwBatchDeletionSummaryDto {
  batch_id: string
  deleted_batches: number
  deleted_items: number
  detached_jobs?: number
  deleted_papers: number
}

/** 删除已取消的组卷网采集批次。 */
export async function deleteZjwBatch(id: string) {
  const { data } = await api.delete<ZjwBatchDeletionSummaryDto>(`/imports/batches/${id}`)
  return data
}

export async function retryZjwBatchItem(
  itemId: string,
  rebuildMissing = false,
  acknowledgedFailureAt?: string,
  expectedJobId?: string,
) {
  const params: Record<string, unknown> = {}
  if (rebuildMissing) params.rebuild_missing = true
  if (acknowledgedFailureAt) params.acknowledged_failure_at = acknowledgedFailureAt
  if (expectedJobId) params.expected_job_id = expectedJobId
  const { data } = await api.post<ZjwBatchDto>(`/imports/batch-items/${itemId}/retry`, undefined, {
    params: Object.keys(params).length > 0 ? params : undefined,
  })
  return data
}

/** 区域清单 v1 中的一道题：裁剪范围、置信度与校验信息。 */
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

/** 区域清单的一条诊断信息，用于裁剪审核界面定位问题。 */
export interface RegionDiagnosticDto {
  code: string
  severity: 'info' | 'warning' | 'error'
  block_id: string
  page_no?: number | null
  rect?: number[] | null
  question_keys?: string[]
  token?: string
}

/** 导入任务的区域详情（v1 与 v2 的公共部分），含清单、诊断与修订号。 */
export interface RegionDetailDto {
  job_id: string
  /** 旧响应缺省为 v1；不得将显式 v2 降级提交。 */
  schema_version?: string
  revision: number
  confirmed_revision: number | null
  recognition_mode: string | null
  /** 只读任务策略快照；旧区域响应允许缺省，不按当前默认解释。 */
  recognition_strategy?: string | null
  review_policy?: string | null
  review_mode?: 'manual' | 'automatic' | null
  reuse_policy?: 'whole-mineru-reuse-v1' | null
  /** 已冻结的复用提取版本；旧任务不能按当前默认版本解释。 */
  reuse_extraction_version?: string | null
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

/** 裁剪片段的角色：题干、续页、答案、解答、配图、表格或共用材料。 */
export type RegionPartRole = 'question' | 'continuation' | 'answer' | 'solution' | 'figure' | 'table' | 'material'
/** 片段与题目答案或解答的关联状态。 */
export type RegionLinkStatus = 'linked' | 'source_absent' | 'not_selected' | 'unresolved'
/** 片段归属：具体题目、共用材料、被排除或未确定。 */
export type RegionOwnerType = 'question' | 'shared_material' | 'excluded' | 'unresolved'

/** 区域清单 v2 的裁剪片段，含来源方式与手工覆盖信息。 */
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

/** 区域清单 v2 中的一道题，在 v1 基础上补充小节与共用材料关联。 */
export interface RegionQuestionV2Dto extends RegionQuestionDto {
  section_key: string | null
  shared_material_keys: string[]
  answer_status: RegionLinkStatus
  solution_status: RegionLinkStatus
  parts: RegionPartV2Dto[]
  draft_bundle_hash?: string | null
  pdf_url?: string | null
}

/** 区域清单 v2 中被多道题共用的材料片段。 */
export interface RegionSharedMaterialDto {
  material_key: string
  question_keys: string[]
  parts: RegionPartV2Dto[]
}

/** 人工新增或覆盖的区域，用于 v2 清单的手工标注。 */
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

/** 对版式块归属与处置的覆盖，用于 v2 清单的证据面板。 */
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

/** 版式块：页码、矩形、类型与阅读顺序，用于裁剪审核的页面画布。 */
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

/** 片段裁剪的实际证据：原始、内容与收缩后的矩形。 */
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

/** 可提交的区域清单 v2 草稿主体。 */
export interface RegionManifestV2Dto {
  schema_version: 'question-regions-v2'
  questions: RegionQuestionV2Dto[]
  shared_materials: RegionSharedMaterialDto[]
  manual_regions: RegionManualDto[]
  block_overrides: RegionBlockOverrideDto[]
}

/** 独立人工恢复元数据；不作为可写 manifest 字段提交。 */
export interface CropRecoveryDto {
  schema_version: 'crop-review-draft-v1'
  policy: 'pdf-draft-v1'
  source_mode: 'mineru_verified' | 'pdf_only'
  reason_code: string
  operation_id: string
  source_sha256: string
  requires_manual_confirmation: true
  manual_content_required: true
  issues: Array<{ code: string; severity: 'warning' | 'error'; block_id?: string; question_keys?: string[]; path?: string }>
  unassigned_block_ids: string[]
  conflicting_block_ids: string[]
}

/** 区域详情 v2：在清单之外附上页面、块、诊断与确认状态。 */
export interface RegionDetailV2Dto extends RegionDetailDto, RegionManifestV2Dto {
  workflow?: ImportWorkflowDto
  recovery?: CropRecoveryDto
  capabilities?: { create_question: boolean; draw_regions: boolean; assign_blocks: boolean; confirm: boolean; manual_content: boolean }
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

/** 判断区域详情是否为 v2 清单（按 schema_version）。 */
export function isRegionDetailV2(detail: RegionDetailDto): detail is RegionDetailV2Dto {
  return detail.schema_version === 'question-regions-v2'
}

/** 确认区域清单时提交的证据摘要与逐题确认哈希。 */
export interface RegionConfirmationEvidence {
  evidence_hash: string
  page_reviewed: true | number[]
  accepted_warning_reasons: Record<string, string>
  bundle_hashes: Record<string, string>
}

/** 确认区域清单的可选参数（逐题确认或批量确认）。 */
export interface RegionConfirmationOptions {
  confirmation_mode?: 'individual' | 'bulk'
}


/** 保存区域清单草稿（带修订号做并发校验），返回最新详情。 */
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
/** 读取区域详情（清单、诊断与修订号）。 */
export async function getImportRegions(jobId: string, signal?: AbortSignal) {
  const { data } = await api.get<RegionDetailDto>(`/imports/${jobId}/regions`, { signal })
  return data
}

/** 免费人工接管：只消费已有来源，operation_id 与来源快照保证幂等。 */
export async function recoverImportRegions(jobId: string, request: RecoverImportRegionsRequest) {
  const { data } = await api.post<RegionDetailV2Dto>(`/imports/${jobId}/regions/recover`, request)
  return data
}

/** 确认区域清单：普通任务继续后续处理，恢复任务仅生成待补录草稿。 */
export async function confirmImportRegions(
  jobId: string,
  expectedRevision: number,
  acceptedWarnings: string[],
  evidence?: RegionConfirmationEvidence,
  options: RegionConfirmationOptions = {},
) {
  const { data } = await api.post<{ confirmed: boolean; dispatched: boolean; revision: number; evidence_hash?: string; workflow?: ImportWorkflowDto; candidate_count?: number }>(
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

/** 取原页预览图（Blob）。 */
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

/** 退回裁剪审核：清空确认状态，返回最新详情。 */
export async function reopenImportRegions(jobId: string, expectedRevision: number) {
  const { data } = await api.post<RegionDetailDto>(`/imports/${jobId}/regions/reopen`, { expected_revision: expectedRevision })
  return data
}

/** 取保存版本的逐题材料 PDF（Blob）。 */
export async function getImportBundlePdf(jobId: string, questionKey: string, bundleHash: string, revision?: number, signal?: AbortSignal) {
  return getBundleAsset(jobId, questionKey, 'pdf', bundleHash, revision, signal)
}

/** 取保存版本的逐题片段图像（Blob）。 */
export async function getImportBundleImage(jobId: string, questionKey: string, partId: string, bundleHash: string, revision?: number, signal?: AbortSignal) {
  return getBundleAsset(jobId, questionKey, `images/${encodeURIComponent(partId)}`, bundleHash, revision, signal)
}

/** 取保存版本的逐题配图（Blob）。 */
export async function getImportBundleFigure(jobId: string, questionKey: string, figureId: string, bundleHash: string, revision?: number, signal?: AbortSignal) {
  return getBundleAsset(jobId, questionKey, `figures/${encodeURIComponent(figureId)}`, bundleHash, revision, signal)
}

async function getBundleAsset(jobId: string, questionKey: string, resource: string, bundleHash: string, revision?: number, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(`/imports/${encodeURIComponent(jobId)}/bundles/${encodeURIComponent(questionKey)}/${resource}`, {
    params: definedParams({ bundle_hash: bundleHash, revision }), responseType: 'blob', signal,
  })
  return data
}


/** 一种识别模式的可用性说明，用于导入表单的识别模式选择。 */
export interface RecognitionModeOptionDto {
  value: 'vision_llm' | 'mineru_llm'
  label: string
  available: boolean
  reason: string | null
  model_name: string | null
  shared: boolean
}

/** 先裁题流水线（mineru-region-v1）的开关与可用性状态。 */
export interface MineruRegionOptionDto {
  pipeline_version: 'mineru-region-v1'
  recognition_mode: 'vision_llm' | 'mineru_llm' | 'mineru'
  deprecated?: boolean
  deprecation_reason?: string | null
  reuse_policy?: 'whole-mineru-reuse-v1'
  reuse_extraction_version?: string | null
  /** 旧响应可能缺少新策略字段；新入口须检查完整策略，不回退旧流程。 */
  recognition_strategy?: 'single-vision-v1' | 'primary-with-ai-review-v1' | 'rule-assembly-ai-review-v1'
  review_policy: 'two-human-gates-v1' | 'ai-exception-review-v1'
  review_mode?: 'manual' | 'automatic'
  model_name?: string | null
  review_model_name?: string | null
  enabled: boolean
  configured: boolean
  available: boolean
  reason: string | null
}

/** PDF 上传与渲染的容量上限配置。 */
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

/** 识别配置选项集合，用于导入表单的识别设置。 */
export interface RecognitionOptionsDto {
  layout: { available: boolean; reason: string | null; model_name: string | null; shared: boolean }
  modes: RecognitionModeOptionDto[]
  default_mode: 'vision_llm' | 'mineru_llm' | null
  mineru_region?: MineruRegionOptionDto
  /** @deprecated 组卷网整卷已弃用，仅兼容保留；后续优化不考虑。 */
  zjw_mineru_region?: MineruRegionOptionDto
  zjw_question?: {
    pipeline_version: 'zjw-question-llm-v1'
    recognition_mode: 'vision_llm'
    recognition_strategy?: 'primary-with-ai-review-v1'
    review_policy?: 'ai-exception-review-v1'
    review_mode?: 'automatic'
    available: boolean
    reason: string | null
    model_name: string | null
    review_model_name?: string | null
    cookie_available: boolean
  }
  metadata_analysis?: {
    available: boolean
    reason: string | null
    scopes: { value: 'hs_required' | 'hs_required_plus_selective'; label: string }[]
    model_name: string | null
    review_model_name: string | null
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

/** 读取可用的识别模式与容量上限配置。 */
export async function getRecognitionOptions() {
  const { data } = await api.get<RecognitionOptionsDto>('/imports/recognition-options')
  return data
}


/** 双路识别对照的人工评价结论。 */
export type RecognitionEvaluationVerdict = 'pending' | 'a_better' | 'b_better' | 'equal' | 'both_wrong'

/** 对照结果中的一张图片资源（页面截图或配图）。 */
export interface RecognitionEvaluationAssetDto {
  part_id?: string
  role?: string | null
  asset_key: string
  artifact_id?: string | null
  name?: string
  url: string | null
}

/** 单路识别的结构化结果：题面、选项、答案与公式。 */
export interface RecognitionEvaluationResultDto {
  stem_markdown: string
  options: Array<{ label: string; text: string }>
  answer: string
  solution: string
  formulas: string[]
}

/** 对照中单路（A 或 B）的执行状态、耗时与识别结果。 */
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

/** 对照中的一道题：A/B 两路结果与人工评价。 */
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

/** 对照任务的统计汇总：成功/失败数与耗时合计。 */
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

/** 双路识别对照数据，用于对照查看页。 */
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

/** 读取双路识别对照数据（逐题结果与统计）。 */
export async function getRecognitionEvaluation(jobId: string, signal?: AbortSignal) {
  const { data } = await api.get<RecognitionEvaluationDto>(
    `/imports/${encodeURIComponent(jobId)}/recognition-evaluation`,
    { signal },
  )
  return data
}

/** 保存某道题的识别评价，返回更新后的题目数据。 */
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

/** 识别评价的可选结论与中文标签。 */
export const RECOGNITION_EVALUATION_VERDICTS: Array<{ value: RecognitionEvaluationVerdict; label: string }> = [
  { value: 'pending', label: '未核对' },
  { value: 'a_better', label: 'A 更好' },
  { value: 'b_better', label: 'B 更好' },
  { value: 'equal', label: '相当' },
  { value: 'both_wrong', label: '两者都错' },
]
