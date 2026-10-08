import { api, definedParams } from './client'
import type { CandidateDto, PaginatedResponse, ReviewActionDto, ReviewBatchItemDto, ReviewItemDto } from './types'

export type PaperReviewFilter = 'actionable' | 'all' | 'completed'
export type PaperCandidateFilter = 'all' | 'pending' | 'approved' | 'rejected' | 'regenerating' | 'failed' | 'history'
export type RegenerationStatus = 'queued' | 'running' | 'failed' | 'completed'

export interface ReviewPaperDto {
  paper_id: string
  paper_title: string
  source_type: string
  import_job_id: string
  total_count: number
  pending_count: number
  approved_count: number
  rejected_count: number
  regenerating_count: number
  regeneration_failed_count: number
  regenerated_pending_count: number
  status: 'pending' | 'approved_with_repairs' | 'approved' | 'rejected'
  updated_at: string
}

export interface PaperCandidateDto extends Omit<ReviewItemDto, 'review_route'> {
  review_route: ReviewItemDto['review_route'] | 'approved' | 'rejected'
  source_order: number
  rejection_reason: string | null
  regeneration_status: RegenerationStatus | null
  regeneration_error: string | null
  regenerated_from_id: string | null
}

export interface PaperApprovalDto {
  items: ReviewBatchItemDto[]
  rejected_items: ReviewBatchItemDto[]
}

export interface PaperApprovalResultDto {
  approved: number
  regeneration_queued: number
  paper_registered: boolean
}

export async function listReviewPapers(params: { status?: PaperReviewFilter; page?: number; page_size?: number } = {}, signal?: AbortSignal) {
  const { data } = await api.get<PaginatedResponse<ReviewPaperDto>>('/reviews/papers', {
    params: definedParams({ page: 1, page_size: 20, ...params }), signal,
  })
  return data
}

export async function listPaperCandidates(paperId: string, params: { status?: PaperCandidateFilter; page?: number; page_size?: number } = {}, signal?: AbortSignal) {
  const { data } = await api.get<PaginatedResponse<PaperCandidateDto>>(`/reviews/papers/${encodeURIComponent(paperId)}/candidates`, {
    params: definedParams({ page: 1, page_size: 20, ...params }), signal,
  })
  return data
}

export async function approveReviewPaper(paperId: string, payload: PaperApprovalDto) {
  const { data } = await api.post<PaperApprovalResultDto>(`/reviews/papers/${encodeURIComponent(paperId)}/approve`, payload)
  return data
}

export async function saveRejectionSuggestion(candidateId: string, payload: { version: number; reason: string }) {
  const { data } = await api.patch<CandidateDto>(`/question-candidates/${encodeURIComponent(candidateId)}/rejection`, payload)
  return data
}

export async function regenerateCandidate(candidateId: string, payload: ReviewActionDto) {
  const { data } = await api.post<CandidateDto>(`/question-candidates/${encodeURIComponent(candidateId)}/regenerate`, payload)
  return data
}

/** operation_id identifies one explicit user operation; reuse it on delivery retry. */
export async function reparseCandidate(candidateId: string, payload: ReviewActionDto & { operation_id: string }) {
  const { data } = await api.post<CandidateDto>(`/question-candidates/${encodeURIComponent(candidateId)}/reparse`, payload)
  return data
}
