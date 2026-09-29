// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/questions.ts）。

import { api, definedParams } from './client'
import type {
  AuditEventDto,
  DuplicateCandidateDto,
  PaginatedResponse,
  QuestionDeletionResultDto,
  QuestionDto,
  QuestionListParams,
  QuestionPaperDto,
  QuestionPatchDto,
  SimilarQuestionsResponse,
} from './types'


export async function listQuestions(params: QuestionListParams = {}) {
  const { data } = await api.get<PaginatedResponse<QuestionDto>>('/questions', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

export async function getQuestion(questionId: string) {
  const { data } = await api.get<QuestionDto>(`/questions/${questionId}`)
  return data
}

export async function updateQuestion(questionId: string, payload: QuestionPatchDto) {
  const { data } = await api.patch<QuestionDto>(`/questions/${questionId}`, payload)
  return data
}

export async function getQuestionPapers(questionId: string) {
  const { data } = await api.get<{ items: QuestionPaperDto[] }>(
    `/questions/${questionId}/papers`,
  )
  return data
}

export async function getQuestionDuplicateCandidates(questionId: string) {
  const { data } = await api.get<{ items: DuplicateCandidateDto[] }>(
    `/questions/${questionId}/duplicate-candidates`,
  )
  return data
}

export async function getSimilarQuestions(questionId: string, limit = 10) {
  const { data } = await api.get<SimilarQuestionsResponse>(
    `/questions/${questionId}/similar`,
    { params: { limit } },
  )
  return data
}

export async function getQuestionAuditEvents(questionId: string) {
  const { data } = await api.get<{ items: AuditEventDto[] }>(
    `/questions/${questionId}/audit-events`,
  )
  return data
}

export async function deleteQuestion(questionId: string) {
  const { data } = await api.delete<QuestionDeletionResultDto>(`/questions/${questionId}`)
  return data
}
