import type { QuestionSummary } from '@/lib/api'

export const TYPE_LABEL: Record<string, string> = {
  choice: '选择题',
  fill_blank: '填空题',
  subjective: '解答题',
  proof: '证明题',
}

const SUBJECT_LABEL: Record<string, string> = {
  math: '数学',
  physics: '物理',
  chemistry: '化学',
}

const DIFFICULTY_EVIDENCE_LABEL: Record<string, string> = {
  step_depth: '步骤层级',
  method_entry: '方法入口',
  exam_position: '考查位置',
  case_parameter: '分类与参数',
  knowledge_span: '知识跨度',
  calculation_load: '计算量',
  condition_transform: '条件转化',
  representation_integration: '表征整合',
}

/**
 * 获取学科中文标签。
 *
 * 参数:
 * subject: 后端学科标识。
 *
 * 返回:
 * 中文学科名；未知值返回原值。
 */
export function getSubjectLabel(subject?: string | null) {
  if (!subject) return '-'
  return SUBJECT_LABEL[subject] || subject
}

/**
 * 生成答案预览文本。
 *
 * 参数:
 * answer: 正式题答案文本。
 *
 * 返回:
 * 最多 80 字的答案摘要；无答案时返回缺答案。
 */
export function getAnswerPreview(answer?: string | null) {
  if (!answer) return '缺答案'
  return answer.length > 80 ? `${answer.slice(0, 80)}...` : answer
}

/**
 * 生成题目知识点和难度摘要。
 *
 * 参数:
 * item: 包含知识点、难度标签和难度分的题目摘要。
 *
 * 返回:
 * 主知识点、难度标签和难度分拼接文本。
 */
export function getTopicText(item: Pick<QuestionSummary, 'knowledge_points' | 'difficulty_label' | 'difficulty_score'>) {
  const topic = item.knowledge_points?.[0]?.name || '未分类'
  const difficulty = item.difficulty_label || '未定难度'
  const score = item.difficulty_score != null ? ` · ${item.difficulty_score}分` : ''
  return `${topic} · ${difficulty}${score}`
}

/**
 * 生成元数据状态说明。
 *
 * 参数:
 * status: 元数据状态值。
 *
 * 返回:
 * 告知题库使用风险的中文提示。
 */
export function getMetadataHint(status?: string | null) {
  if (status === 'confirmed') return '知识点和难度已人工确认。'
  if (status === 'suggested') return '当前是系统建议，建议在审核页确认后再用于组卷。'
  if (status === 'failed') return '自动分类失败，需要人工补充知识点和难度。'
  if (status === 'skipped') return '本题已跳过元数据确认，筛选和组卷命中可能不稳定。'
  return '尚未完成知识点和难度处理。'
}

/**
 * 生成内容状态说明。
 *
 * 参数:
 * status: 内容状态值。
 *
 * 返回:
 * 面向题库使用风险的中文提示。
 */
export function getContentHint(status?: string | null) {
  if (status === 'published') return '题目已经发布到正式题库。'
  if (status === 'ready') return '内容已标记为可入库。'
  if (status === 'needs_review') return '题干、答案或解析仍建议复核。'
  if (status === 'rejected') return '内容已拒绝入库。'
  return '内容状态尚未判定。'
}

/**
 * 从难度元数据中提取可展示证据。
 *
 * 参数:
 * meta: 正式题难度元数据。
 *
 * 返回:
 * 非空维度证据键值列表。
 */
export function getDifficultyEvidence(meta?: Record<string, unknown> | null) {
  const evidence = meta?.evidence
  if (!evidence || typeof evidence !== 'object' || Array.isArray(evidence)) {
    return []
  }

  return Object.entries(evidence as Record<string, unknown>)
    .map(([key, value]) => [key, String(value || '').trim()] as const)
    .filter(([, value]) => value.length > 0)
}

/**
 * 获取难度证据维度中文标签。
 *
 * 参数:
 * key: 难度维度 key。
 *
 * 返回:
 * 中文维度名；未知维度返回原 key。
 */
export function getDifficultyEvidenceLabel(key: string) {
  return DIFFICULTY_EVIDENCE_LABEL[key] || key
}

/**
 * 格式化题目来源页码。
 *
 * 参数:
 * pages: 题目来源页数组。
 *
 * 返回:
 * 页码列表文本；没有来源时返回占位符。
 */
export function formatSourcePages(pages?: Array<Record<string, unknown>> | null) {
  if (!pages || pages.length === 0) return '-'

  return pages
    .map((page) => {
      const pageNo = page.page_no
      return typeof pageNo === 'number' ? `第 ${pageNo} 页` : null
    })
    .filter(Boolean)
    .join('、') || `${pages.length} 处来源`
}

