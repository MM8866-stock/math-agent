// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/reviews.ts）。

import { api } from './client'
import type {
  FigureSupplementDto,
  FigureSupplementResultDto,
  SourceComparisonDto,
} from './types'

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
