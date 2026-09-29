// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/papers.ts）。

import { api, definedParams } from './client'
import type {
  AuditEventDto,
  DeletionSummaryDto,
  PaginatedResponse,
  PaperBatchDeleteResponseDto,
  PaperDto,
  PaperListParams,
  PaperPatchDto,
  PaperQuestionDto,
  ProcessingHistoryDto,
} from './types'


export async function listPapers(params: PaperListParams = {}) {
  const { data } = await api.get<PaginatedResponse<PaperDto>>('/papers', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

export async function getPaper(paperId: string) {
  const { data } = await api.get<PaperDto>(`/papers/${paperId}`)
  return data
}

export async function updatePaper(paperId: string, payload: PaperPatchDto) {
  const { data } = await api.patch<PaperDto>(`/papers/${paperId}`, payload)
  return data
}

export async function getPaperQuestions(paperId: string) {
  const { data } = await api.get<{ items: PaperQuestionDto[] }>(
    `/papers/${paperId}/questions`,
  )
  return data
}

export async function getPaperProcessingHistory(paperId: string) {
  const { data } = await api.get<{ items: ProcessingHistoryDto[] }>(
    `/papers/${paperId}/processing-history`,
  )
  return data
}

export async function getPaperAuditEvents(paperId: string) {
  const { data } = await api.get<{ items: AuditEventDto[] }>(
    `/papers/${paperId}/audit-events`,
  )
  return data
}

export async function deletePaperHistoricalResults(paperId: string) {
  const { data } = await api.delete<DeletionSummaryDto>(
    `/papers/${paperId}/historical-results`,
  )
  return data
}

export async function deletePapers(paperIds: string[]) {
  const { data } = await api.post<PaperBatchDeleteResponseDto>(
    '/papers/batch-delete',
    { paper_ids: paperIds },
  )
  return data
}
