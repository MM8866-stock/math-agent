// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/reviews.ts）。

import { api } from './client'
import type {
  RecognitionReviewDetailDto,
  FigureSupplementDto,
  FigureSupplementResultDto,
  SourceComparisonDto,
} from './types'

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

export async function getCandidateSourcePdf(candidateId: string, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/question-candidates/${candidateId}/source-materials/pdf`,
    { responseType: 'blob', signal },
  )
  return data
}

export async function getCandidateSourcePart(candidateId: string, partId: string, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/question-candidates/${candidateId}/source-materials/parts/${encodeURIComponent(partId)}`,
    { responseType: 'blob', signal },
  )
  return data
}

export async function getCandidateSourceFigure(candidateId: string, figureId: string, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/question-candidates/${encodeURIComponent(candidateId)}/source-materials/figures/${encodeURIComponent(figureId)}`,
    { responseType: 'blob', signal },
  )
  return data
}

export async function getCandidateFigure(candidateId: string, artifactId: string, signal?: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/question-candidates/${candidateId}/figures/${encodeURIComponent(artifactId)}`,
    { responseType: 'blob', signal },
  )
  return data
}

export async function supplementCandidateFigure(candidateId: string, payload: FigureSupplementDto) {
  const { data } = await api.post<FigureSupplementResultDto>(
    `/question-candidates/${candidateId}/figures`,
    payload,
  )
  return data
}
