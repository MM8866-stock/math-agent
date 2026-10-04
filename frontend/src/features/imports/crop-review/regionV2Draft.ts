// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/regionV2Draft.ts）。
/**
 * 模块职责：裁剪清单 v2 草稿的纯函数编辑操作，所有函数都返回新草稿。
 */

import type {
  RegionBlockOverrideDto, RegionDetailV2Dto, RegionLinkStatus, RegionManifestV2Dto,
  RegionManualDto, RegionPartV2Dto, RegionQuestionV2Dto, RegionSharedMaterialDto,
} from '@/lib/api'
import { createManualRegion, manualRegionIds } from './regionDraft'

/** 片段上允许人工修改的字段集合。 */
export type PartPatch = Partial<Pick<RegionPartV2Dto, 'page_no' | 'rect' | 'role' | 'reason' | 'replaces_block_ids'>>
/** 片段角色的可选项，与后端枚举一致。 */
export const REGION_ROLES = ['question', 'continuation', 'figure', 'table', 'answer', 'solution', 'material'] as const
/** 答案/解析与来源的关联状态选项。 */
export const LINK_STATUSES = ['linked', 'source_absent', 'not_selected', 'unresolved'] as const

/** 服务端校验信息保留供对照；任何本地编辑都不伪造 valid 或清除 errors。 */
export function v2DraftFromDetail(detail: RegionDetailV2Dto): RegionManifestV2Dto {
  return structuredClone({
    schema_version: 'question-regions-v2', questions: detail.questions,
    shared_materials: detail.shared_materials ?? [], manual_regions: detail.manual_regions ?? [],
    block_overrides: detail.block_overrides ?? [],
  })
}

/** 把矩形坐标夹到 0..1000 并保留两位小数，与清单精度保持一致。 */
export function quantizeRegionRect(rect: readonly number[]): number[] {
  return rect.map((value) => Math.round(Math.min(1000, Math.max(0, value)) * 100) / 100)
}

function revisedPart(part: RegionPartV2Dto, patch: PartPatch): RegionPartV2Dto {
  return {
    ...part, ...patch, part_id: part.part_id,
    rect: quantizeRegionRect(patch.rect ?? part.rect),
    source: part.source === 'manual_region' ? 'manual_region' : 'manual_override',
  }
}

/** 更新题目内某个片段：共享副本转发到 canonical，并同步手工框记录。 */
export function updateQuestionPart(draft: RegionManifestV2Dto, key: string, partId: string, patch: PartPatch): RegionManifestV2Dto {
  const existing = draft.questions.find((q) => q.question_key === key)?.parts.find((p) => p.part_id === partId)
  if (!existing) return draft
  if (existing.material_key) return updateSharedPart(draft, existing.material_key, existing.shared_part_id ?? existing.part_id, patch)
  const next = structuredClone(draft)
  const question = next.questions.find((q) => q.question_key === key)
  if (!question) return draft
  question.parts = question.parts.map((part) => part.part_id === partId ? revisedPart(part, patch) : part)
  const changed = question.parts.find((part) => part.part_id === partId)
  if (changed) {
    next.manual_regions = next.manual_regions.map((region) => region.manual_id === partId && region.owner_type === 'question' && region.owner_key === key
      ? { ...region, ...manualFromPart(changed, 'question', key) } : region)
  }
  syncStatuses(question)
  return next
}

/** 更新共享材料的 canonical 片段，并同步各题的引用副本。 */
export function updateSharedPart(draft: RegionManifestV2Dto, key: string, partId: string, patch: PartPatch): RegionManifestV2Dto {
  const next = structuredClone(draft)
  const material = next.shared_materials.find((item) => item.material_key === key)
  if (!material) return draft
  material.parts = material.parts.map((part) => part.part_id === partId ? revisedPart(part, { ...patch, role: 'material' }) : part)
  // 根手工记录与 canonical 同步，否则服务端重算会覆盖最新范围。
  if (next.manual_regions.some((region) => region.owner_type === 'shared_material' && region.owner_key === key)) {
    syncSharedManuals(next, material)
  }
  syncSharedCopies(next)
  return next
}

/** 在共享材料内部重排片段顺序，并重建各题引用副本的顺序。 */
export function moveSharedPart(draft: RegionManifestV2Dto, key: string, partId: string, direction: -1 | 1, reason: string): RegionManifestV2Dto {
  const operation = operationReason(reason, `人工重排共享材料 ${key} 的片段`)
  const next = structuredClone(draft)
  const material = next.shared_materials.find((item) => item.material_key === key)
  if (!material) return draft
  const index = material.parts.findIndex((part) => part.part_id === partId)
  const part = material.parts[index]
  const other = material.parts[index + direction]
  if (!part || !other) return draft
  material.parts[index] = other
  material.parts[index + direction] = part
  material.parts = material.parts.map((item) => revisedPart(item, { reason: operation }))
  if (next.manual_regions.some((region) => region.owner_type === 'shared_material' && region.owner_key === key)) syncSharedManuals(next, material)
  // 显式重排 canonical 时，各题引用按同一顺序重建。
  next.questions.forEach((question) => { question.parts = question.parts.filter((item) => item.material_key !== key) })
  syncSharedCopies(next)
  return next
}

/** 删除共享材料片段；删空则移除该材料并解除各题引用。 */
export function deleteSharedPart(draft: RegionManifestV2Dto, key: string, partId: string, reason: string): RegionManifestV2Dto {
  const operation = operationReason(reason, `人工删除共享材料 ${key} 的片段`)
  const next = structuredClone(draft)
  const material = next.shared_materials.find((item) => item.material_key === key)
  const removed = material?.parts.find((part) => part.part_id === partId)
  if (!material || !removed) return draft
  material.parts = material.parts.filter((part) => part.part_id !== partId).map((part) => revisedPart(part, { reason: operation }))
  next.manual_regions = next.manual_regions.filter((region) => !(region.owner_type === 'shared_material' && region.owner_key === key && region.manual_id === partId))
  if (!material.parts.length) {
    next.shared_materials = next.shared_materials.filter((item) => item.material_key !== key)
    next.questions.forEach((q) => { q.shared_material_keys = q.shared_material_keys.filter((item) => item !== key) })
  } else if (next.manual_regions.some((region) => region.owner_type === 'shared_material' && region.owner_key === key)) syncSharedManuals(next, material)
  syncSharedCopies(next)
  return excludeUnused(next, [removed], operation)
}

/** 重设某共享材料被哪些题目引用，并同步各题副本。 */
export function setSharedReferences(draft: RegionManifestV2Dto, key: string, questionKeys: readonly string[]): RegionManifestV2Dto {
  const next = structuredClone(draft)
  next.questions.forEach((question) => {
    question.shared_material_keys = question.shared_material_keys.filter((item) => item !== key)
    if (questionKeys.includes(question.question_key)) question.shared_material_keys.push(key)
  })
  syncSharedCopies(next)
  return next
}

/** 为指定题目新建一份共享材料，并立即补一个默认片段。 */
export function addSharedMaterial(draft: RegionManifestV2Dto, questionKey: string, page: number): RegionManifestV2Dto {
  const next = structuredClone(draft)
  const key = freshKey('material', allIds(next))
  const question = next.questions.find((item) => item.question_key === questionKey)
  if (!question) return draft
  next.shared_materials.push({ material_key: key, question_keys: [questionKey], parts: [] })
  question.shared_material_keys.push(key)
  return addManualPart(next, 'shared_material', key, page)
}

/** 在指定页为题目或共享材料补一个手工框片段。 */
export function addManualPart(draft: RegionManifestV2Dto, owner: 'question' | 'shared_material', key: string, page: number): RegionManifestV2Dto {
  const next = structuredClone(draft)
  const region = createManualRegion({ page, x: 8, y: 12, width: 84, height: 18 }, allIds(next))
  const operation = `人工在第 ${page} 页为${owner === 'question' ? `题目 ${key}` : `共享材料 ${key}`}补框`
  const part: RegionPartV2Dto = {
    part_id: region.id, page_no: page, rect: [80, 120, 920, 300], role: owner === 'question' ? 'question' : 'material',
    source: 'manual_region', block_ids: [], column: 0, reason: operation,
  }
  if (owner === 'question') {
    const question = next.questions.find((item) => item.question_key === key)
    if (!question) return draft
    question.parts.push(part)
    next.manual_regions.push(manualFromPart(part, owner, key))
  } else {
    const material = next.shared_materials.find((item) => item.material_key === key)
    if (!material) return draft
    material.parts.push(part)
    // 根手工清单替换 canonical，保存时须包含已有片段。
    syncSharedManuals(next, material)
    syncSharedCopies(next)
  }
  return next
}

/** 追加一道空白题目，返回新草稿。 */
export function addQuestion(draft: RegionManifestV2Dto): RegionManifestV2Dto {
  const next = structuredClone(draft)
  next.questions.push(emptyQuestion(freshKey('manualq', allIds(next)), next.questions.length + 1))
  return next
}

/** 设置答案/解析的关联状态；与现有片段角色冲突时抛错。 */
export function setQuestionStatus(draft: RegionManifestV2Dto, key: string, field: 'answer_status' | 'solution_status', status: RegionLinkStatus): RegionManifestV2Dto {
  const question = draft.questions.find((q) => q.question_key === key)
  if (!question) return draft
  const role = field === 'answer_status' ? 'answer' : 'solution'
  const label = role === 'answer' ? '答案' : '解析'
  const hasRole = question.parts.some((part) => part.role === role)
  if (status === 'linked' && !hasRole) throw new Error(`请先添加${label}片段，再选择已关联。`)
  if (status !== 'linked' && hasRole) throw new Error(`请先移除${label}片段并处置原块，再选择不关联状态。`)
  return { ...draft, questions: draft.questions.map((q) => q.question_key === key ? { ...q, [field]: status } : q) }
}

/** 在题目内上下移动独占片段；共享副本只能改 canonical，因此拒绝。 */
export function movePart(draft: RegionManifestV2Dto, key: string, partId: string, direction: -1 | 1, reason: string): RegionManifestV2Dto {
  const operation = operationReason(reason, `人工重排题目 ${key} 的片段`)
  const next = structuredClone(draft)
  const question = next.questions.find((q) => q.question_key === key)
  if (!question) return draft
  const index = question.parts.findIndex((part) => part.part_id === partId)
  const part = question.parts[index]
  const target = index + direction
  const other = question.parts[target]
  if (!part || !other) return draft
  if (part.material_key || other.material_key) throw new Error('共享材料在 canonical 中排序，不能单独移动某题的共享副本。')
  question.parts[index] = other
  question.parts[target] = revisedPart(part, { reason: operation })
  return next
}

/** 拆分题目：有多个独占片段时直接拆出，只有一个时沿中线拆成上下两段。 */
export function splitQuestion(draft: RegionManifestV2Dto, key: string, partId: string, reason: string): RegionManifestV2Dto {
  const operation = operationReason(reason, `人工拆分题目 ${key}`)
  let next = structuredClone(draft)
  const index = next.questions.findIndex((q) => q.question_key === key)
  const question = next.questions[index]
  const part = question?.parts.find((p) => p.part_id === partId)
  if (!question || !part) return draft
  if (part.material_key) throw new Error('共享材料不能拆成独占题目，请修改 canonical 或引用关系。')
  const newKey = freshKey('manualq', allIds(next))
  const added = emptyQuestion(newKey, index + 2)
  added.section_key = question.section_key
  added.shared_material_keys = [...question.shared_material_keys]
  const exclusive = question.parts.filter((p) => !p.material_key)
  if (exclusive.length > 1) {
    question.parts = question.parts.filter((p) => p.part_id !== partId)
    added.parts = [revisedPart(part, { reason: operation })]
    next.manual_regions = next.manual_regions.map((region) => region.owner_type === 'question' && region.owner_key === key && region.manual_id === partId
      ? { ...region, owner_key: newKey, question_key: newKey } : region)
    next = reassignBlocks(next, [part], newKey, operation, true)
  } else {
    const [x0, y0, x1, y1] = part.rect
    if (x0 === undefined || y0 === undefined || x1 === undefined || y1 === undefined || y1 - y0 < 0.02) throw new Error('当前片段太薄，不能沿中线拆分。')
    const middle = Math.round((y0 + y1) * 50) / 100
    const lowerId = createManualRegion({ page: part.page_no, x: 0, y: 0, width: 1, height: 1 }, allIds(next)).id
    const replaces = [...new Set([...part.block_ids, ...(part.replaces_block_ids ?? [])])]
    const upper: RegionPartV2Dto = { ...part, rect: [x0, y0, x1, middle], source: 'manual_region', reason: operation, replaces_block_ids: replaces }
    const lower: RegionPartV2Dto = { ...upper, part_id: lowerId, rect: [x0, middle, x1, y1] }
    question.parts = question.parts.map((p) => p.part_id === partId ? upper : p)
    added.parts = [lower]
    next.manual_regions = next.manual_regions.filter((region) => region.manual_id !== partId)
    next.manual_regions.push(manualFromPart(upper, 'question', key), manualFromPart(lower, 'question', newKey))
  }
  question.reviewed = false
  syncStatuses(question)
  syncStatuses(added)
  next.questions.splice(index + 1, 0, added)
  renumber(next)
  syncSharedCopies(next)
  return next
}

/** 把当前题目与下一题合并，转移片段、手工框与块覆盖记录。 */
export function mergeQuestion(draft: RegionManifestV2Dto, key: string, reason: string): RegionManifestV2Dto {
  const operation = operationReason(reason, `人工合并题目 ${key} 与下一题`)
  let next = structuredClone(draft)
  const index = next.questions.findIndex((q) => q.question_key === key)
  const question = next.questions[index]
  const following = next.questions[index + 1]
  if (!question || !following) return draft
  question.shared_material_keys = [...new Set([...question.shared_material_keys, ...following.shared_material_keys])]
  const parts = following.parts.filter((part) => !part.material_key)
  question.parts.push(...parts.map((part) => revisedPart(part, { reason: operation })))
  question.reviewed = false
  syncStatuses(question)
  next.manual_regions = next.manual_regions.map((region) => region.owner_type === 'question' && region.owner_key === following.question_key
    ? { ...region, owner_key: key, question_key: key } : region)
  next.block_overrides = next.block_overrides.map((item) => item.owner_type === 'question' && item.owner_key === following.question_key ? { ...item, owner_key: key, reason: operation } : item)
  next = reassignBlocks(next, parts, key, operation, false)
  next.questions.splice(index + 1, 1)
  renumber(next)
  syncSharedCopies(next)
  return next
}

/** 删除题目内的独占片段，并清理只被它覆盖的块。 */
export function deletePart(draft: RegionManifestV2Dto, key: string, partId: string, reason: string): RegionManifestV2Dto {
  const operation = operationReason(reason, `人工删除题目 ${key} 的片段`)
  const next = structuredClone(draft)
  const question = next.questions.find((q) => q.question_key === key)
  const part = question?.parts.find((p) => p.part_id === partId)
  if (!question || !part) return draft
  if (part.material_key) throw new Error('请在共享材料中修改引用，不能只删除某题的共享副本。')
  question.parts = question.parts.filter((p) => p.part_id !== partId)
  next.manual_regions = next.manual_regions.filter((region) => !(region.owner_type === 'question' && region.owner_key === key && region.manual_id === partId))
  syncStatuses(question)
  return excludeUnused(next, [part], operation)
}

/** 删除整道题及其手工框，并重新编号剩余题目。 */
export function deleteQuestion(draft: RegionManifestV2Dto, key: string, reason: string): RegionManifestV2Dto {
  const operation = operationReason(reason, `人工删除题目 ${key}`)
  const next = structuredClone(draft)
  const deleted = next.questions.find((q) => q.question_key === key)
  if (!deleted) return draft
  next.questions = next.questions.filter((q) => q.question_key !== key)
  next.manual_regions = next.manual_regions.filter((region) => !(region.owner_type === 'question' && region.owner_key === key))
  renumber(next)
  syncSharedCopies(next)
  return excludeUnused(next, deleted.parts.filter((part) => !part.material_key), operation)
}

/** 同一题本页的独占片段均可供人工选择；共享材料必须在 canonical 中编辑。 */
export function mergeablePageParts(question: RegionQuestionV2Dto, page: number): RegionPartV2Dto[] {
  return question.parts.filter((part) => !part.material_key && part.source !== 'shared_material' && part.role !== 'material' && part.page_no === page)
}

/** 只合并指定片段，保留覆盖范围和原块 ID；混合类型由用户明确指定结果角色。 */
export function mergeSelectedParts(
  draft: RegionManifestV2Dto, key: string, partIds: readonly string[], role: RegionPartV2Dto['role'], reason: string,
): RegionManifestV2Dto {
  const next = structuredClone(draft)
  const question = next.questions.find((q) => q.question_key === key)
  if (!question) throw new Error('题目已变化，请重新选择需要合并的片段。')
  const ids = new Set(partIds)
  if (ids.size < 2) throw new Error('请至少勾选两个片段。')
  const targets = question.parts.filter((part) => ids.has(part.part_id))
  const first = targets[0]
  if (!first || targets.length !== ids.size) throw new Error('所选片段已变化，请重新选择。')
  const page = first.page_no
  const eligible = new Set(mergeablePageParts(question, page).map((part) => part.part_id))
  if (targets.some((part) => !eligible.has(part.part_id))) throw new Error('只能合并同一题、同一页的非共享片段。')
  if (!REGION_ROLES.includes(role) || role === 'material') throw new Error('请选择合并后的片段类型。')
  const operation = operationReason(reason, `人工合并题目 ${key} 在第 ${page} 页的 ${targets.length} 个片段`)
  const replaces = [...new Set(targets.flatMap((part) => [...part.block_ids, ...(part.replaces_block_ids ?? [])]))]
  if (replaces.length > 40) throw new Error('合并涉及的原块超过 40 个，请减少本次合并的片段。')
  const union = [
    Math.min(...targets.map((part) => part.rect[0] ?? 1000)), Math.min(...targets.map((part) => part.rect[1] ?? 1000)),
    Math.max(...targets.map((part) => part.rect[2] ?? 0)), Math.max(...targets.map((part) => part.rect[3] ?? 0)),
  ]
  const coveredUnselected = question.parts.flatMap((part, index) => {
    if (ids.has(part.part_id) || part.page_no !== page) return []
    const overlaps = (part.rect[0] ?? 1000) < (union[2] ?? 0) && (part.rect[2] ?? 0) > (union[0] ?? 1000)
      && (part.rect[1] ?? 1000) < (union[3] ?? 0) && (part.rect[3] ?? 0) > (union[1] ?? 1000)
    return overlaps ? [index + 1] : []
  })
  if (coveredUnselected.length) throw new Error(`合并范围覆盖了未选片段 ${coveredUnselected.join('、')}；请改选相邻片段，或先调整框的范围。`)
  const merged: RegionPartV2Dto = {
    part_id: createManualRegion({ page, x: 0, y: 0, width: 1, height: 1 }, allIds(next)).id,
    page_no: page, rect: quantizeRegionRect(union), role,
    source: 'manual_region', block_ids: replaces, column: first.column, reason: operation, replaces_block_ids: replaces,
  }
  const position = question.parts.indexOf(first)
  const kept = question.parts.filter((part) => !ids.has(part.part_id))
  kept.splice(position, 0, merged)
  question.parts = kept
  question.reviewed = false
  next.manual_regions = next.manual_regions.filter((region) => !(region.owner_type === 'question' && region.owner_key === key && ids.has(region.manual_id)))
  next.manual_regions.push(manualFromPart(merged, 'question', key))
  syncStatuses(question)
  return next
}

/** 新增或更新一条块级覆盖记录。 */
export function upsertBlockOverride(draft: RegionManifestV2Dto, override: RegionBlockOverrideDto): RegionManifestV2Dto {
  const found = draft.block_overrides.some((item) => item.block_id === override.block_id)
  return {
    ...draft,
    block_overrides: found ? draft.block_overrides.map((item) => item.block_id === override.block_id ? { ...item, ...override } : item) : [...draft.block_overrides, override],
  }
}

/** 保存与确认共用完整性检查；片段数量只要求非空，不截断或自动合并。 */
export function v2LocalIssues(draft: RegionManifestV2Dto): string[] {
  const issues: string[] = []
  if (!draft.questions.length) issues.push('清单至少需要一道题。')
  if (draft.questions.length > 80) issues.push('题目数量不能超过 80。')
  const parts = [...draft.questions.flatMap((q) => q.parts), ...draft.shared_materials.flatMap((m) => m.parts)]
  parts.forEach((part) => {
    if ((part.reason?.trim().length ?? 0) > 200) issues.push(`片段 ${part.part_id} 的人工修改理由不能超过 200 字。`)
  })
  draft.manual_regions.forEach((region) => {
    if ((region.reason?.trim().length ?? 0) > 200) issues.push(`片段 ${region.manual_id} 的人工修改理由不能超过 200 字。`)
  })
  draft.block_overrides.forEach((item) => {
    if ((item.reason?.trim().length ?? 0) > 80) issues.push(`块 ${item.block_id} 的覆盖理由不能超过 80 字。`)
  })
  draft.questions.forEach((question) => {
    if (!question.parts.length) issues.push(`题目 ${question.question_key} 至少需要一个片段。`)
    for (const [field, role] of [['answer_status', 'answer'], ['solution_status', 'solution']] as const) {
      if ((question[field] === 'linked') !== question.parts.some((part) => part.role === role)) issues.push(`题目 ${question.question_key} 的${role === 'answer' ? '答案' : '解析'}状态与片段角色不一致。`)
    }
  })
  return [...new Set(issues)]
}

function operationReason(reason: string, fallback: string): string {
  return reason.trim() || fallback
}
function allIds(draft: RegionManifestV2Dto): string[] {
  return [...manualRegionIds({ mode: 'vision', questions: [] }, draft), ...draft.questions.map((q) => q.question_key), ...draft.shared_materials.map((m) => m.material_key)]
}
function freshKey(prefix: string, existing: readonly string[]): string {
  let serial = 1
  while (existing.includes(`${prefix}${serial}`)) serial += 1
  return `${prefix}${serial}`
}
function emptyQuestion(key: string, order: number): RegionQuestionV2Dto {
  return {
    question_key: key, source_order: order, question_no: null, section_key: null, confidence: 1,
    reviewed: false, valid: false, errors: [], warnings: [], preview_urls: [], parts: [],
    shared_material_keys: [], answer_status: 'unresolved', solution_status: 'unresolved',
  }
}
function renumber(draft: RegionManifestV2Dto) { draft.questions.forEach((q, index) => { q.source_order = index + 1 }) }
function syncStatuses(question: RegionQuestionV2Dto) {
  for (const [field, role] of [['answer_status', 'answer'], ['solution_status', 'solution']] as const) {
    if (question.parts.some((part) => part.role === role)) question[field] = 'linked'
    else if (question[field] === 'linked') question[field] = 'unresolved'
  }
}
function manualFromPart(part: RegionPartV2Dto, owner: 'question' | 'shared_material', key: string): RegionManualDto {
  return {
    manual_id: part.part_id, page_no: part.page_no, rect: [...part.rect], owner_type: owner, owner_key: key,
    ...(owner === 'question' ? { question_key: key } : {}), role: part.role, reason: part.reason ?? '',
    ...(part.replaces_block_ids ? { replaces_block_ids: [...part.replaces_block_ids] } : {}),
  }
}
function syncSharedManuals(draft: RegionManifestV2Dto, material: RegionSharedMaterialDto) {
  const old = draft.manual_regions.filter((region) => region.owner_type === 'shared_material' && region.owner_key === material.material_key)
  material.parts = material.parts.map((part) => ({
    ...part, source: 'manual_region', role: 'material',
    replaces_block_ids: part.replaces_block_ids ?? old.find((item) => item.manual_id === part.part_id)?.replaces_block_ids ?? [...part.block_ids],
  }))
  draft.manual_regions = draft.manual_regions.filter((region) => !(region.owner_type === 'shared_material' && region.owner_key === material.material_key))
  material.parts.forEach((part) => draft.manual_regions.push({ ...old.find((item) => item.manual_id === part.part_id), ...manualFromPart(part, 'shared_material', material.material_key) }))
}
function sharedCopy(materialKey: string, part: RegionPartV2Dto): RegionPartV2Dto {
  return { ...structuredClone(part), role: 'material', source: 'shared_material', material_key: materialKey, shared_part_id: part.part_id }
}
function syncSharedCopies(draft: RegionManifestV2Dto) {
  draft.shared_materials.forEach((material) => {
    material.question_keys = draft.questions.filter((q) => q.shared_material_keys.includes(material.material_key)).map((q) => q.question_key)
  })
  draft.questions.forEach((question) => {
    const copies = draft.shared_materials.filter((m) => question.shared_material_keys.includes(m.material_key)).flatMap((m) => m.parts.map((p) => sharedCopy(m.material_key, p)))
    const used = new Set<string>()
    const parts = question.parts.flatMap((part) => {
      if (!part.material_key) return [part]
      const canonical = copies.find((copy) => copy.material_key === part.material_key && copy.shared_part_id === (part.shared_part_id ?? part.part_id))
      if (!canonical) return []
      const id = `${canonical.material_key}:${canonical.shared_part_id}`
      if (used.has(id)) return []
      used.add(id)
      return [canonical]
    })
    question.parts = [...copies.filter((copy) => !used.has(`${copy.material_key}:${copy.shared_part_id}`)), ...parts]
  })
}
function excludeUnused(draft: RegionManifestV2Dto, removed: RegionPartV2Dto[], reason: string): RegionManifestV2Dto {
  const used = new Set([...draft.questions.flatMap((q) => q.parts), ...draft.shared_materials.flatMap((m) => m.parts)].flatMap((p) => [...p.block_ids, ...(p.replaces_block_ids ?? [])]))
  let next = draft
  for (const blockId of new Set(removed.flatMap((p) => [...p.block_ids, ...(p.replaces_block_ids ?? [])]))) {
    if (!used.has(blockId)) next = upsertBlockOverride(next, { block_id: blockId, suppressed: true, reason: reason.trim() })
  }
  return next
}
function reassignBlocks(draft: RegionManifestV2Dto, parts: RegionPartV2Dto[], ownerKey: string, reason: string, start: boolean): RegionManifestV2Dto {
  let next = draft
  let first = start
  parts.forEach((part) => part.block_ids.forEach((id) => {
    const role = part.role === 'question' || part.role === 'continuation' ? (first ? 'question_start' : 'question_body') : part.role
    next = upsertBlockOverride(next, { block_id: id, owner_type: 'question', owner_key: ownerKey, role, suppressed: false, reason: reason.trim() })
    first = false
  }))
  return next
}