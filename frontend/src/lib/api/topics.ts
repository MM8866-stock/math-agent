import { api, definedParams } from './client'
import type { TopicListResponse } from './types'

/**
 * 查询知识点目录。
 *
 * 参数:
 * subject: 学科标识。
 *
 * 返回:
 * 按章节分组的知识点列表。
 */
export async function listTopics(subject = 'math') {
  // 知识点列表按章节分组，审核页、题库筛选和分类确认共用。
  const { data } = await api.get<TopicListResponse>('/topics', {
    params: definedParams({ subject }),
  })
  return data
}
