import type { AiReviewCheckName, AiReviewFieldName, AiReviewFieldState, AiReviewV4FieldName } from '@/lib/api'
import { reviewProblemLabel } from '@/lib/view-models/errors'

export const CHECK_LABELS: Record<AiReviewCheckName, string> = {
  source_completeness: '来源材料完整性',
  question_completeness: '题目完整性',
  figure_correspondence: '配图对应关系',
  transcription: '原文转写',
  options_and_formulas: '选项与公式',
  answer_presence: '答案是否齐备',
  solution_presence: '解析是否齐备',
  notes_presence: '备注转录',
  solvable: '题目可解性',
  answer_correctness: '答案正确性',
  solution_consistency: '解析一致性',
}

export const FIELD_LABELS: Record<AiReviewFieldName, string> = {
  stem_text: '题干',
  options_json: '选项',
  answer_text: '答案字段',
  solution_text: '解析字段',
  figures: '配图',
}

export const V4_FIELD_LABELS: Record<AiReviewV4FieldName, string> = { ...FIELD_LABELS, analysis_text: '分析', key_point_text: '点睛', notes_text: '原文备注', formulas: '公式' }

export const FIELD_STATES: Record<AiReviewFieldState, string> = {
  ok: '正常',
  missing: '缺失',
  misplaced: '错位',
  incorrect: '内容有误',
  uncertain: '待确认',
  not_applicable: '不适用',
}

export function shortFieldLabel(value: unknown): string {
  const field = typeof value === 'string' ? value.trim().replace(/^(field_checks|content_checks|fields)\./, '') : ''
  if (Object.prototype.hasOwnProperty.call(V4_FIELD_LABELS, field)) return V4_FIELD_LABELS[field as AiReviewV4FieldName].replace('字段', '')
  if (Object.prototype.hasOwnProperty.call(CHECK_LABELS, field)) return CHECK_LABELS[field as AiReviewCheckName]
  return '识别内容'
}

const VERIFICATION_REASONS: Record<string, string> = {
  transcription_modified: '修改了原文转写',
  options_modified: '调整了选项',
  figures_modified: '调整了配图归属',
  figure_exclusions: '核对拟排除的重复图',
  multi_core_fields_modified: '同时修改多个核心字段',
  solution_figure_found: '识别到解析配图，需确认是否完整',
  solution_figure_uncertain: '需确认原解析是否有配图',
  primary_review_uncertain: '初审仍有疑问',
}

export function verificationReason(reason: string): string {
  if (reason.startsWith('large_rewrite:')) return '大幅调整' + shortFieldLabel(reason.slice('large_rewrite:'.length))
  return Object.hasOwn(VERIFICATION_REASONS, reason) ? VERIFICATION_REASONS[reason] : '初审结果需要独立复核'
}

/** 仅翻译历史提示中的已知字段和代号，不改写题目正文、公式或修正值。 */
export function readableMessage(message: string): string {
  return message
    .replace(/(题目仍有结构或素材问题[：:]\s*)([a-z][\w:-]*)/g, (_, prefix, code) => prefix + reviewProblemLabel(code))
    .replace(/large_rewrite:[a-z_]+/g, verificationReason)
    .replace(/\b(?:(?:field_checks|content_checks|fields)\.)?[a-z][a-z_0-9]*\b/g, (token) => {
      const name = token.split('.').pop() ?? token
      if (Object.hasOwn(V4_FIELD_LABELS, name) || Object.hasOwn(CHECK_LABELS, name)) return shortFieldLabel(name)
      if (Object.hasOwn(VERIFICATION_REASONS, name)) return verificationReason(name)
      if (name.startsWith('ai_review_')) return reviewProblemLabel(name, '审核异常')
      return name.includes('_') ? reviewProblemLabel(name, token) : token
    })
}

const LEGACY_STATES: Record<string, string> = {
  ...FIELD_STATES, ok: '核对无误', complete: '完整', incomplete: '不完整', consistent: '一致', inconsistent: '不一致',
  needs_correction: '需修正', matched: '对应', mismatched: '不对应', present: '有此内容', absent: '无此内容',
  correct: '正确', not_checked: '未检查', passed: '通过', failed: '未通过', deferred: '待后续处理',
}

// 旧版服务器按固定顺序拼接各检查项的状态。只解释记录已有的字段，不能由单项推断整题通过。
const LEGACY_CHECK_FIELDS: Record<AiReviewCheckName, string[]> = {
  source_completeness: ['来源材料', '来源记录'],
  question_completeness: ['来源材料', '题干'],
  figure_correspondence: ['图文关系', '配图'],
  transcription: ['原文转写', '题干', '选项', '答案', '解析', '配图', '备注', '独立公式'],
  options_and_formulas: ['原文转写', '题干', '选项', '独立公式'],
  answer_presence: ['原图', '答案', '来源记录'],
  solution_presence: ['原图', '解析', '来源记录'],
  notes_presence: ['原图', '备注'],
  solvable: ['来源材料', '题干', '答案', '解析'],
  answer_correctness: ['答案'],
  solution_consistency: ['解析'],
}

export function checkEvidence(code: AiReviewCheckName, evidence: string): string {
  const legacy = /^服务端\s+(?:transcription-v[3-7]|compact-v2)[^：:]*枚举投影[^：:]*[：:]\s*/i
  const states = evidence.replace(legacy, '').split(/[,，、]/).map((item) => item.trim())
  if (!legacy.test(evidence) && !states.every((state) => Object.hasOwn(LEGACY_STATES, state))) return readableMessage(evidence)
  return states.map((state, index) => {
    const label = LEGACY_CHECK_FIELDS[code][index] || '其他检查'
    return label + (Object.hasOwn(LEGACY_STATES, state) ? LEGACY_STATES[state] : '待确认')
  }).join('，')
}
