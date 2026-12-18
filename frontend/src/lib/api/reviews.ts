// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/reviews.ts）。
/**
 * 模块职责：审核来源材料与配图的接口封装，多为二进制 Blob 下载。
 */

import { api } from './client'
import type {
  CandidateDto,
  RecognitionReviewDetailDto,
  SourceComparisonDto,
} from './types'

export type SolutionFigureRect = [number, number, number, number]

/** 按当前解析原图和候选版本保存一组有序配图。 */
export async function saveSolutionFigures(candidateId: string, body: {
  version: number
  bundle_hash: string
  content_hash: string
  source_part_id: string
  image_sha256: string
  rects: SolutionFigureRect[]
  reason: string
  confirm_fewer?: boolean
}) {
  const { data } = await api.put<CandidateDto>(`/question-candidates/${encodeURIComponent(candidateId)}/solution-figures`, body)
  return data
}

/** 只读原文证据，不触发识别或复核；不使用响应给出的任意 URL。 */
export async function getRecognitionReview(candidateId: string, signal?: AbortSignal) {
  const { data } = await api.get<RecognitionReviewDetailDto>(
    `/question-candidates/${encodeURIComponent(candidateId)}/recognition-review`, { signal },
  )
  return data
}

/** 仅按候选归属读取已列入识别证据的图片。 */
export async function getRecognitionReviewAsset(candidateId: string, artifactId: string, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/question-candidates/${encodeURIComponent(candidateId)}/recognition-review/assets/${encodeURIComponent(artifactId)}`,
    { signal, responseType: 'blob' },
  )
  return data
}

/** 获取候选项的原文对照数据（分块、配图与校验信息）。 */
export async function getSourceComparison(candidateId: string, signal?: AbortSignal) {
  const { data } = await api.get<SourceComparisonDto>(
    `/question-candidates/${candidateId}/source-comparison`,
    { signal },
  )
  return data
}

/** 下载候选项的来源 PDF（Blob）。 */
export async function getCandidateSourcePdf(candidateId: string, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/question-candidates/${candidateId}/source-materials/pdf`,
    { responseType: 'blob', signal },
  )
  return data
}

/** 下载候选项的来源分块图像（Blob），partId 会做 URL 编码。 */
export async function getCandidateSourcePart(candidateId: string, partId: string, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/question-candidates/${candidateId}/source-materials/parts/${encodeURIComponent(partId)}`,
    { responseType: 'blob', signal },
  )
  return data
}

/** 下载来源材料中的配图（Blob）。 */
export async function getCandidateSourceFigure(candidateId: string, figureId: string, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/question-candidates/${encodeURIComponent(candidateId)}/source-materials/figures/${encodeURIComponent(figureId)}`,
    { responseType: 'blob', signal },
  )
  return data
}

/** 下载候选项的正式题图（Blob）。 */
export async function getCandidateFigure(candidateId: string, artifactId: string, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/question-candidates/${candidateId}/figures/${encodeURIComponent(artifactId)}`,
    { responseType: 'blob', signal },
  )
  return data
}

/** 历史试卷配图核对单仅适用于此题、此版、此来源，不接受客户端指定接口或审核人。 */
export interface ReprintScope {
  job_id: string
  paper_id: string
  candidate_id: string
  version: number
  status: 'approved' | 'review_required'
  bundle_hash: string
  content_hash: string
  review_hash: string
}
export interface ReviewedPair {
  figure_id: string
  kept_figure_id: string
  reason: string
  visual_evidence: string
}
export type ReprintSheet = ReprintScope & { confirmed: false } & (
  { pairs: ReviewedPair[] } | { restore_event_id: string }
)
export interface ReprintReceipt {
  event_id: string
  action: 'review.reprints_applied' | 'review.reprints_restored'
  replayed: boolean
  next_scope: ReprintScope
  excluded: number
}

export async function submitReprintSheet(candidateId: string, sheet: ReprintSheet) {
  const { data } = await api.post<ReprintReceipt>(
    `/question-candidates/${encodeURIComponent(candidateId)}/reprint-repairs`, { ...sheet, confirmed: true },
  )
  return data
}

export interface CandidateAiReviewRetryDto {
  candidate_id: string
  import_job_id: string
  operation_id: string
  queued: boolean
  status: string
}

/** 仅对当前未人工触碰的 AI 审核技术故障单题发起持久重审。 */
export async function retryCandidateAiReview(candidateId: string, operationId: string) {
  const { data } = await api.post<CandidateAiReviewRetryDto>(
    `/question-candidates/${encodeURIComponent(candidateId)}/ai-review/retry`,
    { operation_id: operationId },
  )
  return data
}
