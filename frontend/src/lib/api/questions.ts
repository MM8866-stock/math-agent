import { api, definedParams } from './client'
import type {
  PaginatedResponse,
  QuestionDetail,
  QuestionSearchParams,
  QuestionSummary,
  QuestionZjwSourceHistoryResponse,
} from './types'

/**
 * 搜索正式题库。
 *
 * 参数:
 * params: 关键词、知识点、难度、来源、质量状态和分页筛选。
 *
 * 返回:
 * 带分页信息的正式题摘要列表。
 */
export async function searchQuestions(params: QuestionSearchParams = {}) {
  // 题库搜索组合关键词、知识点、难度、来源和质量状态，是正式题目的主入口。
  const { data } = await api.get<PaginatedResponse<QuestionSummary>>('/questions/search', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

/**
 * 查询正式题详情。
 *
 * 参数:
 * questionId: 正式题编号。
 *
 * 返回:
 * 正式题完整内容、来源和元数据。
 */
export async function getQuestionDetail(questionId: string) {
  const { data } = await api.get<QuestionDetail>(`/questions/${questionId}`)
  return data
}

/**
 * 查询正式题关联的 ZJW 多版本来源历史。
 *
 * 参数:
 * questionId: 正式题编号。
 *
 * 返回:
 * 历史来源题、草稿、render、split run、file/task 追溯列表。
 */
export async function getQuestionZjwSourceHistory(questionId: string) {
  const { data } = await api.get<QuestionZjwSourceHistoryResponse>(
    `/questions/${questionId}/zjw-source-history`,
  )
  return data
}
