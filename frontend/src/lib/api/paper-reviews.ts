import { api, definedParams } from './client'
import type { CandidateDto, PaginatedResponse, ReviewActionDto, ReviewItemDto } from './types'

export type PaperReviewFilter = 'actionable' | 'all' | 'completed'
export type PaperCandidateFilter = 'all' | 'pending' | 'approved' | 'manual_approved' | 'rejected' | 'regenerating' | 'failed' | 'history'
export type RegenerationStatus = 'queued' | 'running' | 'failed' | 'completed'

export interface ReviewPaperDto {
  paper_id: string
  paper_title: string
  source_type: string
  import_job_id: string
  total_count: number
  pending_count: number
  approved_count: number
  manual_approved_count: number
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

export interface PaperReviewSummaryDto {
  paper_id: string
  paper_title: string
  total_count: number
  pending_count: number
  approved_count: number
  manual_approved_count: number
  rejected_count: number
  regenerating_count: number
  regeneration_failed_count: number
}

export interface PaperCandidateListDto extends PaginatedResponse<PaperCandidateDto> {
  paper?: PaperReviewSummaryDto | null
}

export async function listReviewPapers(params: { status?: PaperReviewFilter; page?: number; page_size?: number } = {}, signal?: AbortSignal) {
  const { data } = await api.get<PaginatedResponse<ReviewPaperDto>>('/reviews/papers', {
    params: definedParams({ page: 1, page_size: 20, ...params }), signal,
  })
  return data
}

export async function listPaperCandidates(paperId: string, params: { status?: PaperCandidateFilter; page?: number; page_size?: number } = {}, signal?: AbortSignal) {
  const { data } = await api.get<PaperCandidateListDto>(`/reviews/papers/${encodeURIComponent(paperId)}/candidates`, {
    params: definedParams({ page: 1, page_size: 20, ...params }), signal,
  })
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

export interface ReparsePreviewDto {
  available: boolean
  reason: string | null
  configuration_hash: string | null
  purpose: 'question_secondary_review'
  model_name: string | null
  process_policy_version: number | null
  parameters: {
    max_input_chars: number
    max_output_tokens: number
    timeout_seconds: number
    max_attempts: number
  } | null
}

/** 只读当前视觉配置，不登记操作或发起模型请求。 */
export async function getReparsePreview(candidateId: string, signal?: AbortSignal) {
  const { data } = await api.get<ReparsePreviewDto>(`/question-candidates/${encodeURIComponent(candidateId)}/reparse-preview`, { signal })
  return data
}

/** operation_id identifies one explicit user operation; reuse it on delivery retry. */
export async function reparseCandidate(candidateId: string, payload: ReviewActionDto & { operation_id: string; configuration_hash: string; reason?: string }) {
  const { data } = await api.post<CandidateDto>(`/question-candidates/${encodeURIComponent(candidateId)}/reparse`, payload)
  return data
}

export interface PartialFinalizeDto {
  status: string
  partial: boolean
  published_count: number
  held_count: number
  rejected_count: number
}

/** 先登记已通过的题，其余待审题通过后由服务端按原题序自动补入；仅组卷网试卷。 */
export async function finalizePaperPartial(paperId: string) {
  const { data } = await api.post<PartialFinalizeDto>(`/reviews/papers/${encodeURIComponent(paperId)}/finalize-partial`)
  return data
}
