// 模块职责：本人参考批次的安全文案、人工草稿与最新标签统计；不回显后端原载荷。

import { isRecord } from '@/features/paper-composer/validation'
import { toErrorView } from '@/lib/view-models/errors'
import type {
  BlindEntryView,
  CourseScope,
  CoverageAxis,
  HumanGrade,
  LabelInput,
  LabelView,
  ReviewProgress,
} from './types'

export const COURSE_LABELS: Record<CourseScope, string> = {
  hs_required: '仅必修',
  hs_required_plus_selective: '必修＋选择性必修',
}

export const GRADE_LABELS: Record<HumanGrade, string> = {
  easy: '简单',
  medium: '中等',
  hard: '困难',
  uncertain: '不确定',
}

export const COVERAGE_LABELS: Record<CoverageAxis, string> = {
  question_type: '题型',
  knowledge: '知识点',
  figures: '配图',
  multipart: '多问结构',
  source: '来源覆盖',
  raw_score: '原评分信息',
}

export interface LabelDraft {
  grade: HumanGrade | null
  reason: string
  contaminated: boolean
  content_error: boolean
  solution_conflict: boolean
}

export function draftFromLabel(label: LabelView | null): LabelDraft {
  return {
    grade: label?.grade ?? null,
    reason: label?.reason ?? '',
    contaminated: label?.contaminated ?? false,
    content_error: label?.content_error ?? false,
    solution_conflict: label?.solution_conflict ?? false,
  }
}

export function draftsEqual(left: LabelDraft, right: LabelDraft): boolean {
  return left.grade === right.grade && left.reason === right.reason
    && left.contaminated === right.contaminated && left.content_error === right.content_error
    && left.solution_conflict === right.solution_conflict
}

export function draftMatchesInput(draft: LabelDraft, input: LabelInput): boolean {
  return draft.grade === input.grade && draft.reason.trim() === input.reason
    && draft.contaminated === input.contaminated && draft.content_error === input.content_error
    && draft.solution_conflict === input.solution_conflict
}

export function latestProgress(entries: readonly BlindEntryView[]): ReviewProgress {
  const labels = entries.flatMap((entry) => entry.latest_label ? [entry.latest_label] : [])
  const usable = labels.filter((label) => label.disposition === 'usable_development').length
  return {
    total: entries.length,
    reviewed: labels.length,
    unreviewed: entries.length - labels.length,
    usable_development: usable,
    review_required: labels.length - usable,
  }
}

export interface ReferenceFailure {
  message: string
  conflict: boolean
  authentication: boolean
}

export function referenceFailure(error: unknown, kind: 'read' | 'create' | 'label'): ReferenceFailure {
  const common = toErrorView(error)
  const response = isRecord(error) && isRecord(error.response) ? error.response : null
  const status = response && typeof response.status === 'number' ? response.status : null
  const data = response && isRecord(response.data) ? response.data : null
  const detail = data && isRecord(data.error) ? data.error : data && isRecord(data.detail) ? data.detail : null
  const code = detail && typeof detail.code === 'string' ? detail.code : null
  const authentication = status === 401 || status === 403 || common.forbidden
  const conflict = status === 409 || common.conflict
  if (authentication) return { message: '登录身份无法确认，请重新登录后读取本人批次。', conflict: false, authentication: true }
  if (status === 404 || code === 'RESOURCE_NOT_FOUND') {
    return { message: '参考批次不存在，或不属于当前登录身份。', conflict: false, authentication: false }
  }
  if (conflict) {
    const message = kind === 'label'
      ? code === 'IDEMPOTENCY_CONFLICT'
        ? '标注请求与原修订不一致。请先核对原待办，不会自动换键。'
        : '标注版本已变化。已保留草稿与原请求，请读取当前修订后决定是否重新提交。'
      : '创建请求或原题状态已变化。已保留原请求，请先核对，不会自动换键。'
    return { message, conflict: true, authentication: false }
  }
  if (common.validation || status === 422) {
    return { message: '提交内容不符合要求。已保留草稿，请先核对待办再修改提交。', conflict: false, authentication: false }
  }
  return {
    message: kind === 'read' ? '读取本人参考批次失败，请重新读取。' : '操作结果尚未确认。请核对上次提交，不会自动重发或生成新请求。',
    conflict: false,
    authentication: false,
  }
}

export const STORAGE_WARNING = '本地存储不可用：仅当前页面保留原请求，不能跨刷新恢复。'
export const IDENTITY_CHANGED = '登录身份已变化。已清除可见的旧批次与待办，请重新读取本人批次。'
export const PRIMARY_BUTTON = 'rounded-lg bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 disabled:cursor-not-allowed disabled:opacity-50'
export const SECONDARY_BUTTON = 'rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50'
export const LINK_STYLE = 'text-sm font-medium text-blue-700 underline underline-offset-4 hover:text-blue-900'
export const CARD_STYLE = 'rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6'

export function newReferenceRequestKey(): string {
  // 不以时间戳或随机字符串兜底，避免把不能保证身份的键发到幂等接口。
  return globalThis.crypto.randomUUID()
}

export function countText(actual: number, shortfall: number): string {
  return `实际 ${actual} / 目标 20，缺口 ${shortfall}`
}

export function displayCreatedAt(value: string): string {
  return new Date(value).toLocaleString('zh-CN')
}
