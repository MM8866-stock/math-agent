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
