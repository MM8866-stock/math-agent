// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/candidates.ts）。
/**
 * 模块职责：审核候选项的接口封装（列表、批量操作、审核上下文与通过/关联/驳回）。
 */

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
  ReviewApprovalDto,
} from './types'


/** 分页查询待审核候选项，默认第 1 页 20 条。 */
export async function listReviews(params: ReviewListParams = {}) {
  const { data } = await api.get<PaginatedResponse<ReviewItemDto>>('/reviews', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

/** 批量执行审核动作，返回动作类型与实际处理条数。 */
export async function batchReviews(payload: ReviewBatchDto) {
  const { data } = await api.post<{ action: ReviewBatchDto['action']; processed: number }>(
    '/reviews/batch',
    payload,
  )
  return data
}

/** 获取候选项的审核上下文（原始题面、证据与来源材料）。 */
export async function getReviewContext(candidateId: string) {
  const { data } = await api.get<ReviewContextDto>(
    `/question-candidates/${candidateId}/review-context`,
  )
  return data
}

/** 局部更新候选项字段，返回更新后的候选项。 */
export async function updateCandidate(candidateId: string, payload: CandidatePatchDto) {
  const { data } = await api.patch<CandidateDto>(
    `/question-candidates/${candidateId}`,
    payload,
  )
  return data
}

/** 通过候选项：新管线只记录审核结论，正式题目在整卷定稿时统一生成。 */
export async function approveCandidate(candidateId: string, payload: ReviewActionDto) {
  const { data } = await api.post<ReviewApprovalDto>(
    `/question-candidates/${candidateId}/approve`,
    payload,
  )
  return data
}

/** 把候选项关联到已有题目（判定为重复题），返回更新后的候选项。 */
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

/** 驳回候选项并记录原因，返回更新后的候选项。 */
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
