// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/questions.ts）。
/**
 * 模块职责：题目接口封装（列表、详情、更新、来源试卷、相似题与删除）。
 */

import { api, definedParams } from './client'
import type {
  DuplicateCandidateDto,
  PaginatedResponse,
  QuestionDeletionResultDto,
  QuestionDetailParams,
  QuestionDto,
  QuestionListParams,
  QuestionPaperDto,
  QuestionPatchDto,
  QuestionProcessingDto,
  QuestionSolutionSourcesDto,
  SimilarQuestionsResponse,
  TextbookCatalog,
  TextbookDecision,
  TextbookView,
} from './types'


/** 分页查询题目列表，默认第 1 页 20 条。 */
export async function listQuestions(params: QuestionListParams = {}) {
  const { data } = await api.get<PaginatedResponse<QuestionDto> & { textbook_counts?: Record<string, number> }>('/questions', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
    paramsSerializer: { indexes: null },
  })
  return data
}

/** 获取单个题目详情，可选按来源试卷与卷内题序限定导入 AI 解析。 */
export async function getQuestion(questionId: string, params?: QuestionDetailParams) {
  const query = params?.paper_id
    ? definedParams({
      paper_id: params.paper_id,
      ...(params.source_order !== undefined && Number.isSafeInteger(params.source_order) && params.source_order > 0
        ? { source_order: params.source_order }
        : {}),
    })
    : undefined
  const { data } = await api.get<QuestionDto>(
    `/questions/${encodeURIComponent(questionId)}`,
    query && Object.keys(query).length ? { params: query } : undefined,
  )
  return data
}

/** 只列出当前正式题已发布的原解析来源，不请求图片。 */
export async function getQuestionSolutionSources(questionId: string, signal: AbortSignal) {
  const { data } = await api.get<QuestionSolutionSourcesDto>(
    `/questions/${encodeURIComponent(questionId)}/solution-sources`, { signal },
  )
  return data
}

/** 更新题目字段，返回更新后的题目。 */
export async function updateQuestion(questionId: string, payload: QuestionPatchDto) {
  const { data } = await api.patch<QuestionDto>(`/questions/${questionId}`, payload)
  return data
}

/** 只读取初加工结果；打开页面不会生成任务。 */
export async function getQuestionProcessing(questionId: string, signal?: AbortSignal) {
  const { data } = await api.get<QuestionProcessingDto>(`/questions/${questionId}/processing`, { signal })
  return data
}

/** 用户显式分析/重分析；同一请求键重复提交不会重复排队。 */
export async function requestQuestionProcessing(questionId: string, payload: {
  version: number; input_hash: string; idempotency_key: string
  mode?: 'solution' | 'full'; solution_thinking_level?: 'medium'; preview?: boolean
}, signal?: AbortSignal) {
  const { data } = await api.post<QuestionProcessingDto>(`/questions/${questionId}/processing`, payload, { signal })
  return data
}

export async function decideSolutionPreview(questionId: string, runId: string, payload: {
  action: 'save' | 'discard'; version: number; input_hash: string
}, signal?: AbortSignal) {
  const { data } = await api.post<QuestionProcessingDto>(
    `/questions/${encodeURIComponent(questionId)}/processing/${encodeURIComponent(runId)}/decision`, payload, { signal },
  )
  return data
}

/** 获取题目所属的来源试卷列表。 */
export async function getQuestionPapers(questionId: string) {
  const { data } = await api.get<{ items: QuestionPaperDto[] }>(
    `/questions/${questionId}/papers`,
  )
  return data
}

/** 获取该题目的重复题候选。 */
export async function getQuestionDuplicateCandidates(questionId: string) {
  const { data } = await api.get<{ items: DuplicateCandidateDto[] }>(
    `/questions/${questionId}/duplicate-candidates`,
  )
  return data
}

/** 按向量相似度获取相近题目，默认最多 10 条。 */
export async function getSimilarQuestions(questionId: string, limit = 10) {
  const { data } = await api.get<SimilarQuestionsResponse>(
    `/questions/${questionId}/similar`,
    { params: { limit } },
  )
  return data
}

/** 删除题目，返回删除结果。 */
export async function deleteQuestion(questionId: string) {
  const { data } = await api.delete<QuestionDeletionResultDto>(`/questions/${questionId}`)
  return data
}

export async function getTextbookCatalog(signal?: AbortSignal) {
  const { data } = await api.get<TextbookCatalog>('/textbooks/sh-hs-math', { signal })
  return data
}

export async function saveQuestionTextbook(questionId: string, payload: TextbookDecision) {
  const { data } = await api.put<TextbookView>(`/questions/${encodeURIComponent(questionId)}/textbook`, payload)
  return data
}
