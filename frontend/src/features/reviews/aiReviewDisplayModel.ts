/** AI 审核固定模板展示模型：统一初审/二审/重审中文映射，绝不猜词或暴露内部错误码。 */

import type { AiReviewDto, ReviewContextDto } from '@/lib/api'
import type { AiReviewDisplay, AiReviewDisplayItem, AiReviewFailureReason, AiReviewIssueType } from '@/lib/api/ai-review-display'
import { figureCaption } from '@/components/QuestionContent'

import { verificationReason } from './aiReviewLabels'
import { figureSources } from './sourceReview'

export type DisplayField = NonNullable<AiReviewDisplayItem['field']>
export type DisplayAction = AiReviewDisplayItem['action']
export type DisplayOutcome = AiReviewDisplayItem['outcome']
export type DisplayTone = 'emerald' | 'amber' | 'rose' | 'slate'

export interface AiReviewSourceLocateResult {
  ok: boolean
  message: string
}

export const DISPLAY_FIELD_LABELS: Record<DisplayField, string> = {
  stem_text: '题干',
  options_json: '选项',
  answer_text: '答案',
  analysis_text: '分析',
  solution_text: '解析',
  key_point_text: '点睛',
  notes_text: '备注',
  formulas: '公式',
  figures: '配图',
}

export const DISPLAY_ISSUE_LABELS: Record<AiReviewIssueType, string> = {
  text_missing: '内容漏录',
  text_extra: '内容多录',
  text_incorrect: '文字误录',
  duplicate_transcription: '重复转录',
  formula_missing: '公式漏录',
  formula_symbol: '公式符号有误',
  formula_number: '公式数值有误',
  formula_script: '公式上下标有误',
  formula_structure: '公式结构有误',
  option_missing: '选项缺失',
  option_duplicate: '选项重复',
  option_misplaced: '选项错位',
  option_label: '选项标签有误',
  figure_missing: '配图缺失',
  figure_duplicate: '配图重复',
  figure_assignment: '配图归属有误',
  figure_option_binding: '选项配图绑定有误',
  content_assignment: '字段归属错位',
  subquestion_missing: '小题缺失',
  cross_page_join: '跨页拼接有误',
  order: '内容顺序有误',
  source_unreadable: '原图模糊难辨',
  ambiguous: '原图存在歧义',
  source_conflict: '来源状态不一致',
  source_incomplete: '来源材料不完整',
  asset_unavailable: '图片资产不可用',
  answer_option_mismatch: '答案与选项不匹配',
  figure_reference: '配图引用有误',
  structure_inconsistent: '结构检查未通过',
}

export const DISPLAY_ACTION_LABELS: Record<DisplayAction, string> = {
  add: '补充原文',
  remove: '删除多余内容',
  replace: '修正内容',
  deduplicate: '去除重复',
  reassign: '调整归属',
  reorder: '调整顺序',
  exclude_figure: '排除重复配图',
  none: '未自动修改',
}

export const DISPLAY_OUTCOME_LABELS: Record<DisplayOutcome, string> = {
  applied: '已应用',
  verified: '独立二审已确认',
  pending: '初审建议',
  rejected: '独立二审未采纳',
  unresolved: '待人工核对',
}

export const DISPLAY_STALE_REASONS: Record<'content_changed', string> = {
  content_changed: '题目内容已发生变化',
}

export const DISPLAY_FAILURE_REASON_LABELS: Record<AiReviewFailureReason, string> = {
  timeout: '模型调用超时',
  service_error: '模型服务接口异常',
  model_unavailable: '审核模型暂不可用或未配置',
  budget_exhausted: '自动重试次数已用尽',
  latex_invalid: '模型生成的修正内容未通过公式语法校验',
  response_invalid: '模型返回格式异常或未通过校验',
  source_invalid: '来源原图缺失、超限或已发生变化',
  secondary_failed: '独立二审因技术异常未能完成',
  record_invalid: '审核记录异常，无法确认结果',
}

/** 历史旧记录缺少 display.failure_reason 时的闭合错误码白名单；严禁透传未知错误码或自由文本。 */
const LEGACY_FAILURE_CODE_REASONS: Record<string, AiReviewFailureReason> = {
  ai_review_timeout: 'timeout',
  secondary_review_timeout: 'timeout',
  timeout: 'timeout',
  ai_review_call_failed: 'service_error',
  secondary_review_call_failed: 'service_error',
  ai_review_internal_error: 'service_error',
  ai_review_receipt_unknown: 'service_error',
  ai_review_interrupted: 'service_error',
  ai_review_model_unavailable: 'model_unavailable',
  ai_review_config_invalid: 'model_unavailable',
  secondary_review_unavailable: 'model_unavailable',
  secondary_review_unconfigured: 'model_unavailable',
  secondary_review_disabled: 'model_unavailable',
  secondary_review_model_unavailable: 'model_unavailable',
  ai_review_budget_exhausted: 'budget_exhausted',
  ai_review_invalid_response: 'response_invalid',
  ai_review_identity_mismatch: 'response_invalid',
  ai_review_image_coverage: 'response_invalid',
  ai_review_generation_forbidden: 'response_invalid',
  ai_review_post_repair_verify_invalid: 'response_invalid',
  ai_review_post_repair_verify_mismatch: 'response_invalid',
  ai_review_post_repair_verify_coverage: 'response_invalid',
  ai_review_figure_mapping_incomplete: 'response_invalid',
  ai_review_source_missing: 'source_invalid',
  ai_review_source_invalid: 'source_invalid',
  ai_review_source_too_large: 'source_invalid',
  ai_review_input_too_large: 'source_invalid',
  ai_review_post_repair_verify_input_too_large: 'source_invalid',
  ai_review_source_changed: 'source_invalid',
  ai_review_post_repair_verify_failed: 'secondary_failed',
  invalid_review_record: 'record_invalid',
}

const DEFAULT_FAILURE_REASON_LABEL = '审核流程中断，未返回有效结论'

/** 解析审核失败的纯中文白话原因；优先查服务端声明的 failure_reason，旧数据仅走闭合白名单。 */
export function resolveFailureReasonLabel(display: AiReviewDisplay, review: AiReviewDto): string {
  if (display.failure_reason && Object.hasOwn(DISPLAY_FAILURE_REASON_LABELS, display.failure_reason)) {
    return DISPLAY_FAILURE_REASON_LABELS[display.failure_reason]
  }
  const verification = review.post_repair_verification
  if (verification?.failure_kind === 'technical' && verification.verified !== true) {
    return DISPLAY_FAILURE_REASON_LABELS.secondary_failed
  }
  if (Array.isArray(review.issues)) {
    for (const issue of review.issues) {
      const code = asText(issue?.code)
      if (code && Object.hasOwn(LEGACY_FAILURE_CODE_REASONS, code)) {
        return DISPLAY_FAILURE_REASON_LABELS[LEGACY_FAILURE_CODE_REASONS[code]]
      }
    }
  }
  for (const item of display.items) {
    const code = asText(item.code)
    if (code && Object.hasOwn(LEGACY_FAILURE_CODE_REASONS, code)) {
      return DISPLAY_FAILURE_REASON_LABELS[LEGACY_FAILURE_CODE_REASONS[code]]
    }
  }
  return DEFAULT_FAILURE_REASON_LABEL
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function asText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export interface DisplayHeaderView {
  title: string
  badge: string
  tone: DisplayTone
  conclusion: string
}

export interface ClassifiedDisplayItems {
  pendingConfirm: AiReviewDisplayItem[]
  applied: AiReviewDisplayItem[]
  verified: AiReviewDisplayItem[]
  historicalApplied: AiReviewDisplayItem[]
  historicalOther: AiReviewDisplayItem[]
}

export function classifyDisplayItems(display: AiReviewDisplay): ClassifiedDisplayItems {
  if (display.status === 'stale') {
    const historicalApplied = display.items.filter((item) => item.outcome === 'applied')
    const historicalOther = display.items.filter((item) => item.outcome !== 'applied')
    return {
      pendingConfirm: [],
      applied: [],
      verified: [],
      historicalApplied,
      historicalOther,
    }
  }
  const pendingConfirm: AiReviewDisplayItem[] = []
  const applied: AiReviewDisplayItem[] = []
  const verified: AiReviewDisplayItem[] = []
  for (const item of display.items) {
    if (display.status === 'failed' && !item.field && !item.issue_type && item.action === 'none') {
      continue
    }
    if (item.outcome === 'applied') applied.push(item)
    else if (item.outcome === 'verified') verified.push(item)
    else pendingConfirm.push(item)
  }
  return {
    pendingConfirm,
    applied,
    verified,
    historicalApplied: [],
    historicalOther: [],
  }
}

export function detectSolutionRegenerationFlag(
  review: AiReviewDto,
  candidate?: ReviewContextDto['candidate'] | null,
): { required: true; reason?: string } | null {
  const fromResult = asRecord(asRecord(review.result)?.solution_regeneration_required)
  if (fromResult?.required === true && fromResult.field === 'solution_text') {
    const reason = asText(fromResult.reason)
    return { required: true, ...(reason ? { reason } : {}) }
  }
  const fromProvenance = asRecord(asRecord(candidate?.content_provenance)?.solution_regeneration_required)
  if (fromProvenance?.required === true && fromProvenance.field === 'solution_text') {
    const reason = asText(fromProvenance.reason)
    return { required: true, ...(reason ? { reason } : {}) }
  }
  return null
}

export function resolveDisplayHeader(
  display: AiReviewDisplay,
  options: {
    review: AiReviewDto
    solutionFiguresPending: boolean
    solutionRegenerationRequired: boolean
    classified: ClassifiedDisplayItems
  },
): DisplayHeaderView {
  const { review, solutionFiguresPending, solutionRegenerationRequired, classified } = options
  const verification = review.post_repair_verification
  const secondaryVerified = classified.verified.length > 0
    || (verification?.triggered === true && verification.verified === true)
  const isAdjudicate = verification?.mode === 'adjudicate-v1' && verification.verified === true
  const secondaryOverturned = isAdjudicate && verification?.overturned_primary_needs_review === true
  const secondaryDirectModified = isAdjudicate && (verification?.secondary_modified_fields?.length ?? 0) > 0
  const secondaryTechFailed = display.failure_reason === 'secondary_failed'
    || (verification?.triggered === true
      && verification.verified === false
      && verification.failure_kind === 'technical')

  if (display.status === 'stale') {
    const reasonLabel = display.stale_reason ? DISPLAY_STALE_REASONS[display.stale_reason] : ''
    return {
      title: 'AI 审核已过期',
      badge: '已过期',
      tone: 'slate',
      conclusion: reasonLabel || '旧版本审核结果，不能代表当前内容',
    }
  }

  if (display.status === 'passed') {
    if (solutionFiguresPending) {
      return {
        title: 'AI 审核通过，解析配图待核实',
        badge: '配图待核实',
        tone: 'amber',
        conclusion: '图文转录核对通过；当前仍有解析配图待人工核实。',
      }
    }
    if (solutionRegenerationRequired) {
      return {
        title: 'AI 审核通过，解析待重生成',
        badge: '解析待重生成',
        tone: 'amber',
        conclusion: '图文转录核对通过；解析已标记待后续重生成，不代表解析已验证正确。',
      }
    }
    if (secondaryOverturned) {
      return {
        title: 'AI 审核通过',
        badge: '二审终审放行',
        tone: 'emerald',
        conclusion: '初审存在疑点，独立二审对照原图确认内容无误并自动放行。',
      }
    }
    return {
      title: 'AI 审核通过',
      badge: secondaryVerified ? '独立二审通过' : '图文一致',
      tone: 'emerald',
      conclusion: secondaryVerified
        ? '已完成图文转录核对并通过独立二审复核，未发现需修正的图文差异。'
        : '已完成图文转录核对，未发现需修正的图文差异。',
    }
  }

  if (display.status === 'corrected') {
    const count = classified.applied.length
    const hasGate = solutionFiguresPending || solutionRegenerationRequired
    const title = solutionFiguresPending
      ? 'AI 审核已修正，解析配图待核实'
      : solutionRegenerationRequired
        ? 'AI 审核已修正，解析待重生成'
        : 'AI 审核已自动修正'
    const badge = solutionFiguresPending
      ? '已修正 · 配图待核实'
      : solutionRegenerationRequired
        ? '已修正 · 解析待重生成'
        : secondaryDirectModified
          ? '二审已直接修正'
          : secondaryVerified
            ? '已修正 · 二审通过'
            : '已自动修正'
    const suffix = solutionFiguresPending
      ? '；当前仍有解析配图待人工核实。'
      : solutionRegenerationRequired
        ? '；解析已标记待后续重生成。'
        : '。'
    const conclusion = secondaryDirectModified && !hasGate
      ? '独立二审已对照原图完成终审并直接修正差异。'
      : `已完成图文转录核对并保存 ${count} 项修正${secondaryVerified ? '，已通过独立二审复核' : ''}${suffix}`
    return {
      title,
      badge,
      tone: hasGate ? 'amber' : 'emerald',
      conclusion,
    }
  }

  if (display.status === 'needs_review') {
    const pendingCount = classified.pendingConfirm.length
    const appliedCount = classified.applied.length
    const saved = appliedCount > 0 ? `已保存 ${appliedCount} 项修正` : ''
    const remaining = pendingCount > 0 ? ` ${pendingCount} 项需人工确认` : '待人工确认事项'
    // 二审只复核 AI 图文转录结论；程序结构检查不因二审通过而解除，须明确告诉审核人。
    const conclusion = secondaryVerified
      ? `${saved ? `${saved}，` : ''}图文转录已通过独立二审复核；仍有${remaining}，请逐项对照原图处理。`
      : saved
        ? `${saved}，仍有${remaining}，请逐项对照原图处理。`
        : `有${remaining}，请逐项对照原图处理。`
    return {
      title: 'AI 审核待人工确认',
      badge: '待人工确认',
      tone: 'amber',
      conclusion,
    }
  }

  // status === 'failed'
  return {
    title: 'AI 审核未完成',
    badge: secondaryTechFailed ? '二审技术异常' : '审核失败',
    tone: 'rose',
    conclusion: secondaryTechFailed
      ? '初审已完成，但独立二审因技术异常中断，修正未自动保存；请对照原图人工核对，或回导入中心重试失败审核。'
      : '审核流程中断，不代表题目内容一定有错；请对照原图人工核对，或回导入中心重试失败审核。',
  }
}

export interface DisplayItemHeading {
  title: string
  subtitle: string
  outcomeLabel: string
  outcomeTone: DisplayTone
}

export function formatDisplayItemHeading(
  item: AiReviewDisplayItem,
  options: { historical?: boolean; confirmedDuplicateStem?: boolean } = {},
): DisplayItemHeading {
  const { historical = false, confirmedDuplicateStem = false } = options
  const fieldLabel = item.field ? DISPLAY_FIELD_LABELS[item.field] : '整题'
  const issueLabel = item.issue_type
    ? DISPLAY_ISSUE_LABELS[item.issue_type]
    : confirmedDuplicateStem
      ? DISPLAY_ISSUE_LABELS.duplicate_transcription
      : ''
  const actionLabel = DISPLAY_ACTION_LABELS[item.action]

  const outcomeTone: DisplayTone = item.outcome === 'applied'
    ? (historical ? 'slate' : 'emerald')
    : item.outcome === 'verified'
      ? 'emerald'
      : item.outcome === 'rejected'
        ? 'rose'
        : 'amber'

  const outcomeLabel = historical && item.outcome === 'applied'
    ? '历史已应用'
    : DISPLAY_OUTCOME_LABELS[item.outcome]

  if (item.outcome === 'applied') {
    const title = item.field === 'stem_text' && item.action === 'deduplicate' && !confirmedDuplicateStem
      ? '题干 · 内容修正'
      : `${fieldLabel} · ${issueLabel || actionLabel}`
    if (confirmedDuplicateStem && item.field === 'stem_text') {
      return {
        title: `${DISPLAY_FIELD_LABELS.stem_text} · ${DISPLAY_ISSUE_LABELS.duplicate_transcription}`,
        subtitle: '删除重复题干 1 段，保留一份',
        outcomeLabel,
        outcomeTone,
      }
    }
    const subtitle = item.action === 'exclude_figure'
      ? '已排除重复配图，保留对应主图'
      : item.action === 'reassign' && item.field === 'figures'
        ? '已调整配图归属'
        : item.action === 'deduplicate'
          ? '已按审核结果更新内容'
          : `已${actionLabel}`
    return { title, subtitle, outcomeLabel, outcomeTone }
  }

  if (item.outcome === 'verified') {
    const title = `${fieldLabel} · ${issueLabel || '独立二审复核'}`
    const subtitle = item.action !== 'none'
      ? `独立二审已确认（${actionLabel}）`
      : '独立二审已复核确认'
    return { title, subtitle, outcomeLabel, outcomeTone }
  }

  if (item.outcome === 'pending') {
    const title = `${fieldLabel} · ${issueLabel || '初审建议'}`
    const subtitle = item.action === 'exclude_figure'
      ? '初审建议排除重复配图，尚未自动排除，请对照两图确认'
      : item.action !== 'none'
        ? `初审建议${actionLabel}，未自动应用，请对照原图确认`
        : '初审提出核对建议，未自动修改，请对照原图确认'
    return { title, subtitle, outcomeLabel, outcomeTone }
  }

  if (item.outcome === 'rejected') {
    const title = `${fieldLabel} · ${issueLabel || '独立二审未采纳'}`
    const subtitle = item.action === 'exclude_figure'
      ? '独立二审未确认排除重复配图，两图均已保留，请人工核对'
      : item.action !== 'none'
        ? `初审建议${actionLabel}，独立二审未采纳，内容未保存，请人工核对`
        : '独立二审未采纳初审建议，内容未保存，请人工核对'
    return { title, subtitle, outcomeLabel, outcomeTone }
  }

  // unresolved：服务端给出具体说明时直接展示，否则按字段给出通用提示。
  const title = `${fieldLabel} · ${issueLabel || '待人工核对'}`
  const subtitle = item.detail
    ? item.detail
    : item.action === 'exclude_figure'
      ? '无法自动确认重复配图，请对照两图人工处理'
      : item.field || item.issue_type
        ? '无法自动修复，请对照原图人工核对'
        : '未能完成自动核对，请对照原图人工核对'
  return { title, subtitle, outcomeLabel, outcomeTone }
}

export interface FigureBindingEntry {
  figure_id: string
  role: 'stem' | 'solution' | null
  option_label: string | null
}

export function extractFigureBindings(value: unknown): FigureBindingEntry[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((entry) => {
    const rec = asRecord(entry)
    const figureId = asText(rec?.figure_id)
    if (!figureId) return []
    const role = rec?.role === 'stem' || rec?.role === 'solution' ? rec.role : null
    const optionLabel = typeof rec?.option_label === 'string' && rec.option_label.trim() ? rec.option_label.trim() : null
    return [{ figure_id: figureId, role, option_label: optionLabel }]
  })
}

export function formatFigureRole(entry?: Pick<FigureBindingEntry, 'role' | 'option_label'>): string {
  if (!entry) return '未提供归属'
  if (entry.role === 'solution') return '解析'
  if (entry.role === 'stem') return entry.option_label ? `选项 ${entry.option_label}` : '题干'
  return '未分类'
}

/** 仅当已应用且前后数量有明确证据时返回数量变化；绝不凭猜测补造数量。 */
export function extractExclusionCounts(item: AiReviewDisplayItem): { before: number; after: number } | null {
  if (item.outcome !== 'applied' || item.action !== 'exclude_figure') return null
  if (
    typeof item.before === 'number' && Number.isInteger(item.before) && item.before >= 0
    && typeof item.after === 'number' && Number.isInteger(item.after) && item.after >= 0
    && item.before !== item.after
  ) {
    return { before: item.before, after: item.after }
  }
  const beforeRec = asRecord(item.before)
  const afterRec = asRecord(item.after)
  if (
    typeof beforeRec?.count === 'number' && Number.isInteger(beforeRec.count) && beforeRec.count >= 0
    && typeof afterRec?.count === 'number' && Number.isInteger(afterRec.count) && afterRec.count >= 0
    && beforeRec.count !== afterRec.count
  ) {
    return { before: beforeRec.count, after: afterRec.count }
  }
  if (Array.isArray(item.before) && Array.isArray(item.after)) {
    const beforeBindings = extractFigureBindings(item.before)
    const afterBindings = extractFigureBindings(item.after)
    if (
      beforeBindings.length === item.before.length
      && afterBindings.length === item.after.length
      && beforeBindings.length !== afterBindings.length
    ) {
      return { before: beforeBindings.length, after: afterBindings.length }
    }
  }
  return null
}

export interface ResolvedCandidateFigure {
  kind: 'artifact' | 'source'
  id: string
  label: string
  page?: number
}

/** 仅从候选已登记的 figures 与 split_evidence.figure_refs 定位授权图片入口，不拼接模型 URL。 */
export function resolveCandidateFigureRef(
  candidate: ReviewContextDto['candidate'] | null | undefined,
  figureId: string,
): ResolvedCandidateFigure | null {
  if (!candidate || !figureId.trim()) return null
  const figures = Array.isArray(candidate.figures) ? candidate.figures : []
  const sources = figureSources(candidate.split_evidence)

  // 1. 直接匹配 artifact_id
  const directIndex = figures.findIndex((fig) => fig.artifact_id === figureId)
  if (directIndex >= 0) {
    const fig = figures[directIndex]
    const source = sources.get(fig.artifact_id)
    return {
      kind: 'artifact',
      id: fig.artifact_id,
      label: figureCaption(fig.path, directIndex),
      page: source?.page,
    }
  }

  // 2. 通过唯一 figure_refs.figure_id 匹配候选资产
  const rawRefs = Array.isArray(candidate.split_evidence?.figure_refs)
    ? candidate.split_evidence.figure_refs
    : []
  const matchedRefs = rawRefs.filter((ref) => {
    const rec = asRecord(ref)
    return asText(rec?.figure_id) === figureId
  })
  if (matchedRefs.length !== 1) return null

  const ref = asRecord(matchedRefs[0])
  if (!ref) return null
  const artifactId = asText(ref.artifact_id)
  const refPath = asText(ref.path)
  const partId = asText(ref.source_part_id)
  const partRefs = Array.isArray(candidate.split_evidence?.part_refs)
    ? candidate.split_evidence.part_refs
    : []
  const matchedPart = partRefs.find((part) => asText(asRecord(part)?.part_id) === partId)
  const rawPage = asRecord(matchedPart)?.page_no
  const page = typeof rawPage === 'number' && Number.isInteger(rawPage) && rawPage > 0 ? rawPage : undefined

  if (artifactId) {
    const figIndex = figures.findIndex((fig) => fig.artifact_id === artifactId)
    const fig = figIndex >= 0 ? figures[figIndex] : null
    return {
      kind: 'artifact',
      id: artifactId,
      label: fig ? figureCaption(fig.path, figIndex) : (refPath ? figureCaption(refPath, 0) : '候选配图'),
      page: sources.get(artifactId)?.page ?? page,
    }
  }

  return {
    kind: 'source',
    id: figureId,
    label: refPath ? figureCaption(refPath, 0) : '来源配图',
    page,
  }
}

/** 从证据 image_ids 提取可定位的确认材料 part_id 列表。 */
export function extractSourceLocateTarget(
  imageIds: readonly string[],
  candidate?: ReviewContextDto['candidate'] | null,
): string[] {
  const partIds: string[] = []
  const add = (partId: string) => {
    if (partId && !partIds.includes(partId)) partIds.push(partId)
  }

  const figureToPart = new Map<string, string>()
  const rawRefs = Array.isArray(candidate?.split_evidence?.figure_refs)
    ? candidate.split_evidence.figure_refs
    : []
  for (const ref of rawRefs) {
    const rec = asRecord(ref)
    const fid = asText(rec?.figure_id)
    const pid = asText(rec?.source_part_id)
    if (fid && pid) figureToPart.set(fid, pid)
  }

  for (const rawId of imageIds) {
    const id = rawId.trim()
    if (!id) continue
    if (id.startsWith('part:')) {
      add(id.slice('part:'.length))
    } else if (id.startsWith('figure:')) {
      const fid = id.slice('figure:'.length)
      const pid = figureToPart.get(fid)
      if (pid) add(pid)
    }
  }
  return partIds
}

export interface TechnicalDiagnosticsView {
  modelName: string
  reviewedAt: string
  schema: string
  resultVersion: string
  failureReasonLabel: string
  verificationTriggered: boolean
  verificationVerified: boolean
  verificationModel: string
  verificationReasons: string[]
  verificationFailureKind: string
}

/** 提取只读技术诊断元数据；严禁包含 item.code 或自由模型正文。 */
export function extractTechnicalDiagnostics(
  review: AiReviewDto,
  display?: AiReviewDisplay | null,
): TechnicalDiagnosticsView {
  const model = asRecord(review.model)
  const verification = review.post_repair_verification
  const modelName = model?.model_name !== undefined && model?.model_name !== null ? String(model.model_name) : ''
  const reviewedAt = asText(review.reviewed_at)
  const schema = asText(review.response_schema) || asText(review.schema) || asText(asRecord(review.result)?.schema_version)
  const resultVersion = typeof review.result_version === 'number' ? String(review.result_version) : ''
  const failureReasonLabel = display
    ? (display.failure_reason || display.status === 'failed'
      ? resolveFailureReasonLabel(display, review)
      : '')
    : (review.status === 'failed'
      ? resolveFailureReasonLabel({ status: 'failed', items: [] }, review)
      : '')
  const verificationTriggered = verification?.triggered === true
  const verificationVerified = verification?.verified === true
  const verificationModel = asText(verification?.model_name)
  const verificationReasons = Array.isArray(verification?.reasons)
    ? verification.reasons.map(asText).filter(Boolean).map(verificationReason)
    : []
  const verificationFailureKind = asText(verification?.failure_kind) === 'technical'
    ? '技术异常'
    : asText(verification?.failure_kind) ? '复核未通过' : ''

  return {
    modelName,
    reviewedAt,
    schema,
    resultVersion,
    failureReasonLabel,
    verificationTriggered,
    verificationVerified,
    verificationModel,
    verificationReasons,
    verificationFailureKind,
  }
}
