// 模块职责：组卷状态、刷新存储和响应共用的运行时契约校验。

import {
  COMPOSER_DIFFICULTIES,
  COMPOSER_SUBJECTS,
  ENGLISH_GRADES,
  ENGLISH_QUESTION_KINDS,
  QUESTION_KINDS,
  type ComposerConditions,
  type ComposerDifficulty,
  type ComposerDifficultyOptions,
  type ComposerOptions,
  type ComposerSubject,
  type EnglishGrade,
  type PaperListView,
  type PaperSummaryView,
  type CountRow,
  type Counts,
  type GenerationResult,
  type PaperView,
  type QuestionKind,
  type SaveInput,
} from './types'
import { conditionsSubject, isShanghaiComposerSubject } from './subject'

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function isUuid(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
}

export function isPreviewHash(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{64}$/.test(value)
}

function isNonnegativeInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function isCounts(value: unknown): value is Counts {
  if (!isRecord(value)) return false
  let total = 0
  for (const kind of QUESTION_KINDS) {
    const count = value[kind]
    if (!isNonnegativeInteger(count) || count > 200) return false
    total += count
  }
  return total >= 1 && total <= 200
}

export function isComposerSubject(value: unknown): value is ComposerSubject {
  return COMPOSER_SUBJECTS.some((subject) => subject === value)
}

export function isEnglishGrade(value: unknown): value is EnglishGrade {
  return ENGLISH_GRADES.some((grade) => grade === value)
}

export function isComposerDifficulty(value: unknown): value is ComposerDifficulty {
  return COMPOSER_DIFFICULTIES.some((difficulty) => difficulty === value)
}

function isDifficultyOptions(value: unknown): value is ComposerDifficultyOptions {
  if (!Array.isArray(value)) return false
  // 兼容旧服务端只提供不限；新契约的四档必须完整且按约定顺序返回。
  return (value.length === 1 && value[0] === 'any')
    || (value.length === COMPOSER_DIFFICULTIES.length
      && COMPOSER_DIFFICULTIES.every((difficulty, index) => value[index] === difficulty))
}

function isQuestionIdList(value: unknown, expectedTotal: number): value is string[] {
  if (!Array.isArray(value) || value.length < 1 || value.length > 200 || value.length !== expectedTotal) {
    return false
  }
  const seen = new Set<string>()
  for (const item of value) {
    if (!isUuid(item)) return false
    const lower = item.toLowerCase()
    if (seen.has(lower)) return false
    seen.add(lower)
  }
  return true
}

export function isComposerConditions(value: unknown): value is ComposerConditions {
  if (!isRecord(value) || !isCounts(value.counts) || !isComposerDifficulty(value.difficulty)) return false
  if (value.subject !== undefined && !isComposerSubject(value.subject)) return false
  const subject: ComposerSubject = value.subject ?? 'math'
  if (!Array.isArray(value.knowledge_ids)) return false
  if (!value.knowledge_ids.every((id: unknown) => typeof id === 'string' && id.trim().length > 0)) {
    return false
  }
  if (isShanghaiComposerSubject(subject)) {
    if (!isEnglishGrade(value.grade)
      || value.knowledge_mode !== 'all'
      || value.taxonomy_version_id !== null
      || value.knowledge_ids.length !== 0
      || value.difficulty !== 'any'
      || value.counts.proof !== 0) return false
    if (value.exclude_student_id !== undefined && value.exclude_student_id !== null) return false
    if (value.question_ids === undefined || value.question_ids === null) return true
    const expectedTotal = value.counts.choice + value.counts.fill_blank + value.counts.subjective
    return isQuestionIdList(value.question_ids, expectedTotal)
  }
  if (value.grade !== undefined && value.grade !== null) return false
  if (value.question_ids !== undefined && value.question_ids !== null) return false
  if (value.exclude_student_id !== undefined && value.exclude_student_id !== null && !isUuid(value.exclude_student_id)) return false
  if (value.knowledge_mode === 'all') {
    return value.taxonomy_version_id === null && value.knowledge_ids.length === 0
  }
  return value.knowledge_mode === 'selected'
    && isUuid(value.taxonomy_version_id)
    && value.knowledge_ids.length > 0
}

export function copyConditions(value: ComposerConditions): ComposerConditions {
  const base: ComposerConditions = {
    knowledge_mode: value.knowledge_mode,
    taxonomy_version_id: value.taxonomy_version_id,
    knowledge_ids: [...value.knowledge_ids],
    difficulty: value.difficulty,
    counts: {
      choice: value.counts.choice,
      fill_blank: value.counts.fill_blank,
      subjective: value.counts.subjective,
      proof: value.counts.proof,
    },
  }
  const hasQuestionIds = value.question_ids !== undefined && value.question_ids !== null
  const hasExcludeStudent = value.exclude_student_id !== undefined && value.exclude_student_id !== null
  if ((value.subject === undefined || value.subject === 'math')
    && (value.grade === undefined || value.grade === null)
    && !hasQuestionIds
    && !hasExcludeStudent) {
    return base
  }
  return {
    ...(value.subject !== undefined ? { subject: value.subject } : {}),
    ...(value.grade !== undefined ? { grade: value.grade } : {}),
    ...base,
    ...(hasExcludeStudent ? { exclude_student_id: value.exclude_student_id } : {}),
    ...(hasQuestionIds
      ? { question_ids: Array.isArray(value.question_ids) ? [...value.question_ids] : value.question_ids }
      : {}),
  }
}

export function isSaveInput(value: unknown): value is SaveInput {
  return isRecord(value)
    && typeof value.title === 'string'
    && value.title.trim().length >= 1
    && value.title.trim().length <= 120
    && isPreviewHash(value.preview_hash)
}

export function copySaveInput(value: SaveInput): SaveInput {
  return { title: value.title.trim(), preview_hash: value.preview_hash }
}

function isCountRow(value: unknown, requested: number): value is CountRow {
  return isRecord(value)
    && value.requested === requested
    && isNonnegativeInteger(value.available)
    && isNonnegativeInteger(value.actual)
    && isNonnegativeInteger(value.shortfall)
    && value.actual === Math.min(requested, value.available)
    && value.shortfall === requested - value.actual
}

export function isCountRows(
  value: unknown,
  conditions: ComposerConditions,
): value is Record<QuestionKind, CountRow> {
  return isRecord(value)
    && QUESTION_KINDS.every((kind) => isCountRow(value[kind], conditions.counts[kind]))
}

export function sameCountRows(
  left: Record<QuestionKind, CountRow>,
  right: Record<QuestionKind, CountRow>,
): boolean {
  return QUESTION_KINDS.every((kind) => (
    left[kind].requested === right[kind].requested
    && left[kind].available === right[kind].available
    && left[kind].actual === right[kind].actual
    && left[kind].shortfall === right[kind].shortfall
  ))
}

export function isTimestamp(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0 && Number.isFinite(Date.parse(value))
}

export function isFreshPreview(paper: PaperView, now = Date.now()): boolean {
  return paper.state === 'preview'
    && isTimestamp(paper.expires_at)
    && Date.parse(paper.expires_at) > now
}

export function isPaperSummary(value: unknown): value is PaperSummaryView {
  if (!isRecord(value)
    || !isUuid(value.id)
    || !isComposerConditions(value.conditions)
    || !isCountRows(value.counts, value.conditions)
    || !isPreviewHash(value.preview_hash)
    || !isTimestamp(value.created_at)) return false
  if (value.state === 'preview') {
    if (!isTimestamp(value.expires_at) || value.saved_at !== null) return false
    if (value.title !== null && (typeof value.title !== 'string' || value.title.trim().length > 120)) return false
  } else if (value.state === 'saved') {
    if (value.expires_at !== null || !isTimestamp(value.saved_at)
      || typeof value.title !== 'string' || value.title.trim().length < 1 || value.title.trim().length > 120) return false
  } else return false
  const rows = value.counts
  const actual = QUESTION_KINDS.reduce((total, kind) => total + rows[kind].actual, 0)
  const shortfall = QUESTION_KINDS.reduce((total, kind) => total + rows[kind].shortfall, 0)
  return actual >= 1 && actual <= 200 && value.result_status === (shortfall === 0 ? 'complete' : 'partial')
}

export function isPaperView(value: unknown): value is PaperView {
  if (!isPaperSummary(value) || !isRecord(value)
    || !Array.isArray(value.items) || value.items.length === 0 || value.items.length > 200) return false

  const paperSubject = conditionsSubject(value.conditions)
  const manualQuestionIds = isShanghaiComposerSubject(paperSubject) && Array.isArray(value.conditions.question_ids)
    ? value.conditions.question_ids
    : null
  if (manualQuestionIds !== null
    && (value.result_status !== 'complete' || value.items.length !== manualQuestionIds.length)) {
    return false
  }
  const actual = { choice: 0, fill_blank: 0, subjective: 0, proof: 0 }
  const ids = new Set<string>()
  const snapshotIds = new Set<string>()
  const sourceIds = new Set<string>()
  for (let index = 0; index < value.items.length; index += 1) {
    const item: unknown = value.items[index]
    if (!isRecord(item)
      || !isUuid(item.id)
      || item.position !== index + 1
      || !isUuid(item.snapshot_id)
      || !isUuid(item.source_question_id)
      || typeof item.source_available !== 'boolean'
      || !isRecord(item.snapshot)) return false
    if (manualQuestionIds !== null
      && item.source_question_id.toLowerCase() !== manualQuestionIds[index].toLowerCase()) {
      return false
    }
    const snapshot = item.snapshot
    if (isShanghaiComposerSubject(paperSubject)) {
      if (snapshot.subject !== paperSubject) return false
    } else if (snapshot.subject !== undefined && snapshot.subject !== null && snapshot.subject !== 'math') {
      return false
    }
    const kind = QUESTION_KINDS.find((candidate) => candidate === snapshot.question_type)
    if (!kind) return false
    const id = item.id.toLowerCase()
    const snapshotId = item.snapshot_id.toLowerCase()
    const sourceId = item.source_question_id.toLowerCase()
    if (ids.has(id) || snapshotIds.has(snapshotId) || sourceIds.has(sourceId)) return false
    ids.add(id)
    snapshotIds.add(snapshotId)
    sourceIds.add(sourceId)
    actual[kind] += 1
  }
  let totalShortfall = 0
  for (const kind of QUESTION_KINDS) {
    if (actual[kind] !== value.counts[kind].actual) return false
    totalShortfall += value.counts[kind].shortfall
  }
  return value.result_status === (totalShortfall === 0 ? 'complete' : 'partial')
}

export function isPaperList(value: unknown, page: number, pageSize: number): value is PaperListView {
  if (!isRecord(value) || value.page !== page || value.page_size !== pageSize
    || !isNonnegativeInteger(value.total) || !Array.isArray(value.items)
    || value.items.length > pageSize || value.items.length > value.total) return false
  const ids = new Set<string>()
  for (const item of value.items) {
    if (!isPaperSummary(item) || item.state !== 'saved' || ids.has(item.id.toLowerCase())) return false
    ids.add(item.id.toLowerCase())
  }
  return true
}

export function isComposerOptions(
  value: unknown,
  expectedSubject?: ComposerSubject,
): value is ComposerOptions {
  if (!isRecord(value) || !isComposerSubject(value.subject) || value.stage !== 'high_school'
    || (expectedSubject !== undefined && value.subject !== expectedSubject)
    || !Array.isArray(value.question_types)
    || !isRecord(value.limits) || value.limits.per_type_min !== 0 || value.limits.per_type_max !== 200
    || value.limits.total_min !== 1 || value.limits.total_max !== 200
    || !Array.isArray(value.scales) || value.scales.length !== 0 || !Array.isArray(value.taxonomies)) return false
  const questionTypes = value.question_types
  if (isShanghaiComposerSubject(value.subject)) {
    return questionTypes.length === ENGLISH_QUESTION_KINDS.length
      && ENGLISH_QUESTION_KINDS.every((kind, index) => questionTypes[index] === kind)
      && Array.isArray(value.difficulty_options)
      && value.difficulty_options.length === 1
      && value.difficulty_options[0] === 'any'
      && value.taxonomies.length === 0
  }
  if (questionTypes.length !== QUESTION_KINDS.length
    || !QUESTION_KINDS.every((kind, index) => questionTypes[index] === kind)
    || !isDifficultyOptions(value.difficulty_options)) return false
  const versionIds = new Set<string>()
  for (const tree of value.taxonomies) {
    if (!isRecord(tree) || !isRecord(tree.taxonomy) || !Array.isArray(tree.entries)) return false
    const version = tree.taxonomy
    if (!isUuid(version.version_id) || versionIds.has(version.version_id.toLowerCase())
      || typeof version.version_key !== 'string' || !version.version_key.trim()
      || typeof version.title !== 'string' || !version.title.trim()
      || !isPreviewHash(version.content_hash) || version.status !== 'published' || !isTimestamp(version.published_at)
      || !isNonnegativeInteger(version.entry_count) || version.entry_count < tree.entries.length
      || !Array.isArray(version.course_scopes) || version.course_scopes.length === 0
      || !version.course_scopes.every((scope: unknown) => scope === 'hs_required' || scope === 'hs_required_plus_selective')) return false
    versionIds.add(version.version_id.toLowerCase())
    const stableIds = new Set<string>()
    for (const entry of tree.entries) {
      if (!isRecord(entry) || typeof entry.stable_id !== 'string' || !entry.stable_id.trim()
        || stableIds.has(entry.stable_id) || typeof entry.name !== 'string' || !entry.name.trim()
        || entry.category !== 'knowledge'
        || (entry.parent_stable_id !== null && typeof entry.parent_stable_id !== 'string')
        || (entry.course_scope !== 'hs_required' && entry.course_scope !== 'hs_required_plus_selective' && entry.course_scope !== 'tool_prerequisite')
        || (entry.aliases !== null && (!Array.isArray(entry.aliases) || !entry.aliases.every((alias: unknown) => typeof alias === 'string')))
        || (entry.description !== null && typeof entry.description !== 'string')) return false
      stableIds.add(entry.stable_id)
    }
  }
  return true
}

export function isGenerationResult(
  value: unknown,
  conditions: ComposerConditions,
): value is GenerationResult {
  if (!isRecord(value) || !isCountRows(value.counts, conditions)) return false
  const rows = value.counts
  const actual = QUESTION_KINDS.reduce((total, kind) => total + rows[kind].actual, 0)
  if (Array.isArray(conditions.question_ids) && value.result_status !== 'complete') return false
  if (value.result_status === 'empty') return value.preview === null && actual === 0
  return actual > 0
    && isPaperView(value.preview)
    && value.preview.state === 'preview'
    && value.result_status === value.preview.result_status
    && sameCountRows(value.counts, value.preview.counts)
}
