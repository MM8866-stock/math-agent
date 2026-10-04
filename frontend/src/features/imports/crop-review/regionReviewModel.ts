// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/regionReviewModel.ts）。
/**
 * 模块职责：裁剪校对的展示模型：角色/错误文案、配色、待修统计与画布框构造。
 */

import type { RegionDetailV2Dto, RegionManifestV2Dto, RegionPartRole, RegionQuestionV2Dto } from '@/lib/api'
import type { CanvasBox } from './RegionPageCanvas'

/** 题框配色循环使用；红色保留给待修题。 */
const PALETTE = ['#2563eb', '#059669', '#d97706', '#7c3aed', '#db2777', '#0891b2', '#65a30d', '#ea580c']

/** 片段角色到中文标签的映射。 */
export const ROLE_LABELS: Record<RegionPartRole, string> = {
  question: '题干', continuation: '续段', figure: '配图', table: '表格', answer: '答案', solution: '解析', material: '共享材料',
}
const ROLE_SHORT: Partial<Record<RegionPartRole, string>> = {
  continuation: '续', figure: '图', table: '表', answer: '答', solution: '解', material: '材',
}
const ERROR_LABELS: Record<string, string> = {
  overlap: '片段互相重叠',
  too_many_parts: '旧版片段数量校验，请重新保存',
  exclusive_pollution: '框里混入了其他题的内容',
  manual_reason_required: '缺少修改说明',
  invalid_parts: '没有片段',
  replaced_block_not_covered: '新框没有盖住原来的内容',
  dangling_shared_material: '共享材料引用失效',
  manual_region_unassigned: '手工框没有归属题目',
}

/** 把后端错误码翻成中文；未登记的错误码原样返回。 */
export function errorLabel(code: string): string {
  return ERROR_LABELS[code] ?? code
}
/** 按题目序号循环取题框颜色。 */
export function questionColor(index: number): string {
  return PALETTE[index % PALETTE.length] ?? '#2563eb'
}
/** 题目标签：有题号时用「第 N 题」，否则退回内部 key。 */
export function questionLabel(question: Pick<RegionQuestionV2Dto, 'question_no' | 'question_key'>): string {
  return question.question_no?.trim() ? `第 ${question.question_no} 题` : `题 ${question.question_key}`
}

/** 保存版本中需要修的题：服务端判无效、带错误码或被硬错误点名。本地编辑不会让它变绿。 */
export function invalidQuestionErrors(detail: RegionDetailV2Dto): Map<string, string[]> {
  const result = new Map<string, string[]>()
  const add = (key: string, code: string) => {
    const codes = result.get(key) ?? []
    if (!codes.includes(code)) codes.push(code)
    result.set(key, codes)
  }
  detail.questions.forEach((q) => {
    q.errors.forEach((code) => add(q.question_key, code))
    if (!q.valid && !q.errors.length) add(q.question_key, 'invalid')
  })
  detail.errors.forEach((item) => add(item.question_key, item.code))
  ;[...detail.hard_errors, ...detail.diagnostics.filter((issue) => issue.severity === 'error')]
    .forEach((issue) => (issue.question_keys ?? []).forEach((key) => add(key, issue.code)))
  return result
}

/** 每页有几道待修题（按保存版本的片段所在页统计）。 */
export function errorCountByPage(detail: RegionDetailV2Dto, invalid: Map<string, string[]>): Map<number, number> {
  const counts = new Map<number, number>()
  detail.questions.forEach((q) => {
    if (!invalid.has(q.question_key)) return
    new Set(q.parts.map((part) => part.page_no)).forEach((pageNo) => counts.set(pageNo, (counts.get(pageNo) ?? 0) + 1))
  })
  return counts
}

/** 把某页的片段转成画布框，并标注是否待修、是否可编辑与是否属于当前选中题。 */
export function pageBoxes(draft: RegionManifestV2Dto, page: number, invalid: Map<string, string[]>, selectedKey: string): CanvasBox[] {
  return draft.questions.flatMap((q, index) => q.parts.filter((part) => part.page_no === page).map((part) => ({
    id: `${q.question_key}:${part.part_id}`,
    questionKey: q.question_key,
    partId: part.part_id,
    rect: part.rect,
    label: `${q.question_no?.trim() || q.question_key}${ROLE_SHORT[part.role] ? `·${ROLE_SHORT[part.role]}` : ''}`,
    color: questionColor(index),
    error: invalid.has(q.question_key),
    editable: !part.material_key,
    related: q.question_key === selectedKey,
  })))
}

/** 一页上所有片段的几何签名；签名不变说明该页的人工核对依然成立。 */
export function pageSignature(manifest: Pick<RegionManifestV2Dto, 'questions'>, page: number): string {
  return JSON.stringify(manifest.questions
    .map((q) => [q.question_key, q.parts.filter((part) => part.page_no === page).map((part) => [part.part_id, part.role, part.rect])] as const)
    .filter(([, parts]) => parts.length))
}

/** 本页有片段的题（按清单顺序），以及尚无任何片段、需要补框的题。 */
export function questionsOnPage(draft: RegionManifestV2Dto, page: number): RegionQuestionV2Dto[] {
  return draft.questions.filter((q) => !q.parts.length || q.parts.some((part) => part.page_no === page))
}

/** 把新建题目按首个片段位置插入到正确的题序，而不是一律排在末尾。 */
export function placeQuestion(draft: RegionManifestV2Dto, key: string): RegionManifestV2Dto {
  const target = draft.questions.find((q) => q.question_key === key)
  const anchor = target?.parts[0]
  if (!target || !anchor) return draft
  const position = (q: RegionQuestionV2Dto) => {
    const first = q.parts[0]
    return first ? first.page_no * 10000 + (first.rect[1] ?? 0) : Number.POSITIVE_INFINITY
  }
  const others = draft.questions.filter((q) => q.question_key !== key)
  const index = others.findIndex((q) => position(q) > position(target))
  const questions = index < 0 ? [...others, target] : [...others.slice(0, index), target, ...others.slice(index)]
  return { ...draft, questions: questions.map((q, order) => ({ ...q, source_order: order + 1 })) }
}
