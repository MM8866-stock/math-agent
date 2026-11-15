// 模块职责：参考批次的逐层白名单解析，拒绝私有字段和不自洽的响应。

import { isPreviewHash, isRecord, isUuid } from '@/features/paper-composer/validation'
import {
  COURSE_SCOPES,
  COVERAGE_AXES,
  HUMAN_GRADES,
  OPTION_LABELS,
  QUESTION_TYPES,
  type BlindEntryView,
  type BlindFigure,
  type BlindOption,
  type BlindQuestion,
  type CountFields,
  type CoverageSummary,
  type CreateReferenceInput,
  type CreateReferenceResult,
  type ExclusionReason,
  type LabelInput,
  type LabelResult,
  type LabelView,
  type ReferenceList,
  type ReferenceSummary,
  type ReferenceView,
  type ReviewProgress,
} from './types'

export function exactKeys(value: Record<string, unknown>, expected: readonly string[]): boolean {
  return Object.keys(value).length === expected.length && expected.every(key => Object.hasOwn(value, key))
}

function oneOf<T extends string>(value: unknown, choices: readonly T[]): value is T {
  return typeof value === 'string' && choices.some(choice => choice === value)
}

function integer(value: unknown, minimum = 0, maximum = Number.MAX_SAFE_INTEGER): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum && value <= maximum
}

function nullableText(value: unknown): value is string | null {
  return value === null || typeof value === 'string'
}

function timestamp(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0 && Number.isFinite(Date.parse(value))
}

function reasonText(value: unknown): value is string {
  // Python/Pydantic 的字符上限按 Unicode codepoint，而非 UTF-16 单元计数。
  return typeof value === 'string' && Array.from(value).length <= 600
}

function parseArray<T>(value: unknown, parser: (item: unknown) => T | null): T[] | null {
  if (!Array.isArray(value)) return null
  const result: T[] = []
  for (const item of value) {
    const parsed = parser(item)
    if (parsed === null) return null
    result.push(parsed)
  }
  return result
}

export function parseCreateReferenceInput(value: unknown): CreateReferenceInput | null {
  if (!isRecord(value) || !exactKeys(value, ['request_key', 'course_scope'])
    || !isUuid(value.request_key) || !oneOf(value.course_scope, COURSE_SCOPES)) return null
  return { request_key: value.request_key, course_scope: value.course_scope }
}

export function parseLabelInput(value: unknown): LabelInput | null {
  if (!isRecord(value) || !exactKeys(value, [
    'request_key', 'entry_id', 'content_hash', 'expected_version', 'grade', 'reason',
    'contaminated', 'content_error', 'solution_conflict',
  ]) || !isUuid(value.request_key) || !isUuid(value.entry_id) || !isPreviewHash(value.content_hash)
    || !integer(value.expected_version) || !oneOf(value.grade, HUMAN_GRADES)
    || typeof value.reason !== 'string' || typeof value.contaminated !== 'boolean'
    || typeof value.content_error !== 'boolean' || typeof value.solution_conflict !== 'boolean') return null
  const reason = value.reason.trim()
  if (!reasonText(reason)) return null
  return {
    request_key: value.request_key,
    entry_id: value.entry_id,
    content_hash: value.content_hash,
    expected_version: value.expected_version,
    grade: value.grade,
    reason,
    contaminated: value.contaminated,
    content_error: value.content_error,
    solution_conflict: value.solution_conflict,
  }
}

function parseOption(value: unknown): BlindOption | null {
  if (!isRecord(value) || !exactKeys(value, ['label', 'text'])
    || !(value.label === null || oneOf(value.label, OPTION_LABELS)) || typeof value.text !== 'string') return null
  return { label: value.label, text: value.text }
}

function parseFigure(value: unknown): BlindFigure | null {
  if (!isRecord(value) || !exactKeys(value, ['artifact_id', 'path', 'role', 'option_label'])
    || !isUuid(value.artifact_id) || typeof value.path !== 'string'
    || !(value.role === null || value.role === 'stem' || value.role === 'solution')
    || !(value.option_label === null || oneOf(value.option_label, OPTION_LABELS))) return null
  return { artifact_id: value.artifact_id, path: value.path, role: value.role, option_label: value.option_label }
}

export function parseBlindQuestion(value: unknown): BlindQuestion | null {
  if (!isRecord(value) || !exactKeys(value, [
    'question_type', 'course_scope', 'stem_text', 'options', 'answer_text', 'solution_text',
    'notes_text', 'formulas', 'figures',
  ]) || !oneOf(value.question_type, QUESTION_TYPES) || !oneOf(value.course_scope, COURSE_SCOPES)
    || !nullableText(value.stem_text) || !nullableText(value.answer_text)
    || !nullableText(value.solution_text) || !nullableText(value.notes_text)) return null
  const options = parseArray(value.options, parseOption)
  const formulas = parseArray(value.formulas, item => typeof item === 'string' ? item : null)
  const figures = parseArray(value.figures, parseFigure)
  if (options === null || formulas === null || figures === null) return null
  return {
    question_type: value.question_type,
    course_scope: value.course_scope,
    stem_text: value.stem_text,
    options,
    answer_text: value.answer_text,
    solution_text: value.solution_text,
    notes_text: value.notes_text,
    formulas,
    figures,
  }
}

const COUNT_KEYS = ['requested_count', 'available_count', 'actual_count', 'shortfall_count'] as const

function parseCounts(value: Record<string, unknown>): CountFields | null {
  if (value.requested_count !== 20 || !integer(value.available_count)
    || !integer(value.actual_count, 0, 20) || !integer(value.shortfall_count, 0, 20)
    || value.actual_count !== Math.min(20, value.available_count)
    || value.shortfall_count !== 20 - value.actual_count) return null
  return {
    requested_count: 20,
    available_count: value.available_count,
    actual_count: value.actual_count,
    shortfall_count: value.shortfall_count,
  }
}

function parseCoverage(value: unknown): CoverageSummary | null {
  if (!isRecord(value) || !exactKeys(value, [
    'axis', 'candidate_strata_count', 'covered_strata_count', 'uncovered_strata_count',
    'unknown_candidate_count', 'unknown_sample_count',
  ]) || !oneOf(value.axis, COVERAGE_AXES) || !integer(value.candidate_strata_count)
    || !integer(value.covered_strata_count) || !integer(value.uncovered_strata_count)
    || !integer(value.unknown_candidate_count) || !integer(value.unknown_sample_count)
    || value.covered_strata_count + value.uncovered_strata_count !== value.candidate_strata_count
    || value.unknown_sample_count > value.unknown_candidate_count) return null
  return {
    axis: value.axis,
    candidate_strata_count: value.candidate_strata_count,
    covered_strata_count: value.covered_strata_count,
    uncovered_strata_count: value.uncovered_strata_count,
    unknown_candidate_count: value.unknown_candidate_count,
    unknown_sample_count: value.unknown_sample_count,
  }
}

function parseSummary(value: unknown): ReferenceSummary | null {
  if (!isRecord(value) || !exactKeys(value, [
    ...COUNT_KEYS, 'id', 'course_scope', 'purpose', 'sampling_version', 'content_hash', 'created_at', 'coverage',
  ]) || !isUuid(value.id) || !oneOf(value.course_scope, COURSE_SCOPES)
    || value.purpose !== 'development' || value.sampling_version !== 'reference-v1'
    || !isPreviewHash(value.content_hash) || !timestamp(value.created_at)) return null
  const counts = parseCounts(value)
  const coverage = parseArray(value.coverage, parseCoverage)
  if (!counts || counts.actual_count === 0 || coverage === null || coverage.length !== COVERAGE_AXES.length
    || coverage.some((row, index) => row.axis !== COVERAGE_AXES[index]
      || row.unknown_candidate_count > counts.available_count || row.unknown_sample_count > counts.actual_count)) return null
  return {
    ...counts,
    id: value.id,
    course_scope: value.course_scope,
    purpose: 'development',
    sampling_version: 'reference-v1',
    content_hash: value.content_hash,
    created_at: value.created_at,
    coverage,
  }
}

export function parseReferenceResult(value: unknown): CreateReferenceResult | null {
  if (!isRecord(value) || !exactKeys(value, [...COUNT_KEYS, 'result_status', 'reference_set'])) return null
  const counts = parseCounts(value)
  if (!counts) return null
  const status = counts.actual_count === 0 ? 'empty' : counts.actual_count === 20 ? 'complete' : 'partial'
  if (value.result_status !== status) return null
  const reference = value.reference_set === null ? null : parseSummary(value.reference_set)
  if ((reference === null) !== (counts.actual_count === 0)
    || (counts.actual_count === 0 && value.reference_set !== null)
    || (reference !== null && COUNT_KEYS.some(key => reference[key] !== counts[key]))) return null
  return { ...counts, result_status: status, reference_set: reference }
}

function parseProgress(value: unknown): ReviewProgress | null {
  if (!isRecord(value) || !exactKeys(value, [
    'total', 'reviewed', 'unreviewed', 'usable_development', 'review_required',
  ]) || !integer(value.total, 0, 20) || !integer(value.reviewed) || !integer(value.unreviewed)
    || !integer(value.usable_development) || !integer(value.review_required)
    || value.reviewed + value.unreviewed !== value.total
    || value.usable_development + value.review_required !== value.reviewed) return null
  return {
    total: value.total,
    reviewed: value.reviewed,
    unreviewed: value.unreviewed,
    usable_development: value.usable_development,
    review_required: value.review_required,
  }
}

function parseLabel(value: unknown): LabelView | null {
  if (!isRecord(value) || !exactKeys(value, [
    'id', 'version', 'phase', 'grade', 'reason', 'contaminated', 'content_error', 'solution_conflict',
    'exclusion_reasons', 'disposition', 'created_at',
  ]) || !isUuid(value.id) || !integer(value.version, 1) || value.phase !== 'blind'
    || !oneOf(value.grade, HUMAN_GRADES) || !reasonText(value.reason)
    || typeof value.contaminated !== 'boolean' || typeof value.content_error !== 'boolean'
    || typeof value.solution_conflict !== 'boolean' || !timestamp(value.created_at)
    || !Array.isArray(value.exclusion_reasons)) return null
  const excluded: ExclusionReason[] = []
  if (value.grade === 'uncertain') excluded.push('uncertain')
  if (value.contaminated) excluded.push('contaminated')
  if (value.content_error) excluded.push('content_error')
  if (value.solution_conflict) excluded.push('solution_conflict')
  const disposition = excluded.length ? 'review_required' : 'usable_development'
  if (value.disposition !== disposition || value.exclusion_reasons.length !== excluded.length
    || value.exclusion_reasons.some((reason, index) => reason !== excluded[index])) return null
  return {
    id: value.id,
    version: value.version,
    phase: 'blind',
    grade: value.grade,
    reason: value.reason,
    contaminated: value.contaminated,
    content_error: value.content_error,
    solution_conflict: value.solution_conflict,
    exclusion_reasons: excluded,
    disposition,
    created_at: value.created_at,
  }
}

function parseEntry(value: unknown): BlindEntryView | null {
  if (!isRecord(value) || !exactKeys(value, ['id', 'position', 'question', 'latest_label', 'label_version'])
    || !isUuid(value.id) || !integer(value.position, 1, 20) || !integer(value.label_version)) return null
  const question = parseBlindQuestion(value.question)
  const label = value.latest_label === null ? null : parseLabel(value.latest_label)
  if (!question || (value.latest_label !== null && label === null) || value.label_version !== (label?.version ?? 0)) return null
  return { id: value.id, position: value.position, question, latest_label: label, label_version: value.label_version }
}

export function parseLabelResult(value: unknown): LabelResult | null {
  if (!isRecord(value) || !exactKeys(value, ['set_id', 'entry_id', 'content_hash', 'label', 'progress'])
    || !isUuid(value.set_id) || !isUuid(value.entry_id) || !isPreviewHash(value.content_hash)) return null
  const label = parseLabel(value.label)
  const progress = parseProgress(value.progress)
  if (!label || !progress) return null
  return { set_id: value.set_id, entry_id: value.entry_id, content_hash: value.content_hash, label, progress }
}

export function parseReferenceView(value: unknown): ReferenceView | null {
  if (!isRecord(value) || !exactKeys(value, ['reference_set', 'progress', 'entries'])) return null
  const reference = parseSummary(value.reference_set)
  const progress = parseProgress(value.progress)
  const entries = parseArray(value.entries, parseEntry)
  if (!reference || !progress || entries === null || entries.length !== reference.actual_count
    || progress.total !== entries.length || new Set(entries.map(row => row.id)).size !== entries.length
    || entries.some((row, index) => row.position !== index + 1 || row.question.course_scope !== reference.course_scope)) return null
  const labels = entries.flatMap(row => row.latest_label === null ? [] : [row.latest_label])
  if (progress.reviewed !== labels.length
    || progress.review_required !== labels.filter(row => row.disposition === 'review_required').length) return null
  return { reference_set: reference, progress, entries }
}

export function parseReferenceList(value: unknown): ReferenceList | null {
  if (!isRecord(value) || !exactKeys(value, ['items', 'total', 'page', 'page_size'])
    || !integer(value.total) || !integer(value.page, 1) || !integer(value.page_size, 1, 100)) return null
  const items = parseArray(value.items, parseSummary)
  if (items === null || items.length > Math.min(value.page_size, value.total)
    || new Set(items.map(row => row.id)).size !== items.length) return null
  return { items, total: value.total, page: value.page, page_size: value.page_size }
}
