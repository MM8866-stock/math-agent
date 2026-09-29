// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/candidates.ts）。

import { api, definedParams } from './client'
import type {
  CandidateDto,
  CandidatePatchDto,
  PaginatedResponse,
  ReviewActionDto,
  ReviewBatchDto,
  ReviewContextDto,
  ReviewItemDto,
  ReviewListParams,
  ReviewQuestionDto,
} from './types'


export async function listReviews(params: ReviewListParams = {}) {
  const { data } = await api.get<PaginatedResponse<ReviewItemDto>>('/reviews', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

export async function batchReviews(payload: ReviewBatchDto) {
  const { data } = await api.post<{ action: ReviewBatchDto['action']; processed: number }>(
    '/reviews/batch',
    payload,
  )
  return data
}

export async function getReviewContext(candidateId: string) {
  const { data } = await api.get<ReviewContextDto>(
    `/question-candidates/${candidateId}/review-context`,
  )
  return data
}

export async function updateCandidate(candidateId: string, payload: CandidatePatchDto) {
  const { data } = await api.patch<CandidateDto>(
    `/question-candidates/${candidateId}`,
    payload,
  )
  return data
}

export async function approveCandidate(candidateId: string, payload: ReviewActionDto) {
  const { data } = await api.post<ReviewQuestionDto>(
    `/question-candidates/${candidateId}/approve`,
    payload,
  )
  return data
}

export async function linkDuplicateCandidate(
  candidateId: string,
  payload: ReviewActionDto & { question_id: string },
) {
  const { data } = await api.post<CandidateDto>(
    `/question-candidates/${candidateId}/link-duplicate`,
    payload,
  )
  return data
}

export async function rejectCandidate(
  candidateId: string,
  payload: ReviewActionDto & { reason: string },
) {
  const { data } = await api.post<CandidateDto>(
    `/question-candidates/${candidateId}/reject`,
    payload,
  )
  return data
}
