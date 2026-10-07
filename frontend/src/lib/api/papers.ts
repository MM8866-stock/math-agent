// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/papers.ts）。
/**
 * 模块职责：试卷接口封装（列表、详情、元数据更新、题目/处理历史/审计事件与删除）。
 */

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


/** 分页查询试卷列表，默认第 1 页 20 条。 */
export async function listPapers(params: PaperListParams = {}) {
  const { data } = await api.get<PaginatedResponse<PaperDto>>('/papers', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

/** 获取单个试卷详情。 */
export async function getPaper(paperId: string) {
  const { data } = await api.get<PaperDto>(`/papers/${paperId}`)
  return data
}

/** 更新试卷元数据，返回更新后的试卷。 */
export async function updatePaper(paperId: string, payload: PaperPatchDto) {
  const { data } = await api.patch<PaperDto>(`/papers/${paperId}`, payload)
  return data
}

/** 获取试卷下的题目列表。 */
export async function getPaperQuestions(paperId: string) {
  const { data } = await api.get<{ items: PaperQuestionDto[] }>(
    `/papers/${paperId}/questions`,
  )
  return data
}

/** 获取试卷的处理历史记录。 */
export async function getPaperProcessingHistory(paperId: string) {
  const { data } = await api.get<{ items: ProcessingHistoryDto[] }>(
    `/papers/${paperId}/processing-history`,
  )
  return data
}

/** 获取试卷的审计事件列表。 */
export async function getPaperAuditEvents(paperId: string) {
  const { data } = await api.get<{ items: AuditEventDto[] }>(
    `/papers/${paperId}/audit-events`,
  )
  return data
}

/** 删除试卷的历史处理结果，返回删除统计。 */
export async function deletePaperHistoricalResults(paperId: string) {
  const { data } = await api.delete<DeletionSummaryDto>(
    `/papers/${paperId}/historical-results`,
  )
  return data
}

/** 批量删除试卷，返回每份试卷的删除结果。 */
export async function deletePapers(paperIds: string[]) {
  const { data } = await api.post<PaperBatchDeleteResponseDto>(
    '/papers/batch-delete',
    { paper_ids: paperIds },
  )
  return data
}
