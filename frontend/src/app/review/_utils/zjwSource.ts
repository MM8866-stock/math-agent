import type { DraftDetail } from '@/lib/api'

/**
 * 从草稿绑定详情中提取 ZJW 来源题编号。
 *
 * 参数:
 * draft: 草稿详情。
 *
 * 返回:
 * 可用于 ZJW 来源详情 API 的来源题编号；没有稳定绑定时返回 null。
 */
export function getZjwSourceQuestionId(draft: Pick<DraftDetail, 'binding_detail'> | null | undefined) {
  const bindingDetail = draft?.binding_detail
  if (!bindingDetail || typeof bindingDetail !== 'object') return null
  const sourceQuestionId = (bindingDetail as Record<string, unknown>).source_question_id
  return typeof sourceQuestionId === 'string' && sourceQuestionId.trim() ? sourceQuestionId.trim() : null
}
