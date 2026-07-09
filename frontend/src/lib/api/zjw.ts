import { api } from './client'
import type {
  ZjwPaperDetailResponse,
  ZjwPaperRetryRequest,
  ZjwQuestionRetryRequest,
  ZjwRetryResponse,
  ZjwSourceQuestionDetail,
} from './types'

/**
 * 查询组卷网来源题详情。
 *
 * 参数:
 * sourceQuestionId: 来源题编号，必须来自草稿绑定详情或 ZJW 来源接口。
 *
 * 返回:
 * 来源试卷、来源元数据、预览、切题证据和关联草稿/正式题信息。
 */
export async function getZjwSourceQuestion(sourceQuestionId: string) {
  const { data } = await api.get<ZjwSourceQuestionDetail>(`/zjw/questions/${sourceQuestionId}`)
  return data
}

/**
 * 查询组卷网来源试卷详情。
 *
 * 参数:
 * paperId: 来源试卷编号。
 *
 * 返回:
 * 来源试卷摘要、渲染/切题状态、当前来源题和失败题清单。
 */
export async function getZjwPaperDetail(paperId: string) {
  const { data } = await api.get<ZjwPaperDetailResponse>(`/zjw/papers/${paperId}`)
  return data
}

/**
 * 按来源题粒度重试组卷网导入子阶段。
 *
 * 参数:
 * sourceQuestionId: 来源题编号。
 * body: 题目级重试阶段，只允许 split_match/draft/classify。
 *
 * 返回:
 * 后端接受重试后的任务或状态信息。
 */
export async function retryZjwQuestion(sourceQuestionId: string, body: ZjwQuestionRetryRequest) {
  const { data } = await api.post<ZjwRetryResponse>(`/zjw/questions/${sourceQuestionId}/retry`, body)
  return data
}

/**
 * 按来源试卷粒度重试组卷网导入子阶段。
 *
 * 参数:
 * paperId: 来源试卷编号。
 * body: 试卷级重试阶段，只允许 collect/render/mineru/split。
 *
 * 返回:
 * 后端接受重试后的任务或状态信息。
 */
export async function retryZjwPaper(paperId: string, body: ZjwPaperRetryRequest) {
  const { data } = await api.post<ZjwRetryResponse>(`/zjw/papers/${paperId}/retry`, body)
  return data
}
