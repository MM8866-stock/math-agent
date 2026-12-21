// 模块职责：严格收窄不可变题文投影，保留选项身份及配图归属，不猜测缺失字段。

import type { EnglishGroupDto, EnglishReadingPassage } from '@/lib/api/types'
import { parseEnglishGroupDto } from '@/lib/english-group'
import { isOptionLabel, storedOptions } from '@/lib/question-options'

import { englishQuestionKindLabel, normalizeEnglishReadingPassage } from '@/lib/subjects'

import { conditionsSubject } from './subject'
import { QUESTION_KINDS, type PaperView, type QuestionKind } from './types'
import { isRecord, isUuid } from './validation'

export interface SnapshotFigure {
  artifact_id: string
  path: string
  role: 'stem' | 'solution' | null
  option_label: string | null
}

export interface SnapshotOption {
  label: string
  text: string
}

export interface QuestionSnapshot {
  presentation?: unknown
  questionNumber: number | null
  questionType: QuestionKind
  englishQuestionKind?: string | null
  englishKindLabel?: string | null
  englishReadingPassage?: EnglishReadingPassage | null
  englishGroup?: EnglishGroupDto | null
  subject: string | null
  stage: string | null
  grade: string | null
  stem: string | null
  answer: string | null
  analysis: string | null
  solution: string | null
  keyPoint: string | null
  notes: string | null
  options: SnapshotOption[]
  figures: SnapshotFigure[]
  formulas: unknown
}

function isNullableText(value: unknown): value is string | null {
  return value === null || typeof value === 'string'
}

function isOptionalNullableText(value: unknown): value is string | null | undefined {
  return value === undefined || value === null || typeof value === 'string'
}

function parseOptions(value: unknown): SnapshotOption[] | null {
  if (value === null) return []
  let raw: unknown = value
  if (isRecord(value) && 'options' in value) {
    raw = value.options
  } else if (isRecord(value)) {
    const mapped: SnapshotOption[] = []
    for (const [label, text] of Object.entries(value)) {
      if (!isOptionLabel(label) || typeof text !== 'string') return null
      mapped.push({ label, text })
    }
    return mapped
  }
  if (!Array.isArray(raw) || raw.length > 8) return null
  if (!raw.every((item: unknown) => (
    typeof item === 'string'
    || (isRecord(item) && typeof item.text === 'string'
      && (item.label === undefined || item.label === null || typeof item.label === 'string'))
  ))) return null

  const stored = storedOptions(raw)
  if (stored.length !== raw.length) return null
  const structured = stored.some((option) => option.label !== null)
  const options: SnapshotOption[] = []
  const labels = new Set<string>()
  for (let index = 0; index < stored.length; index += 1) {
    const option = stored[index]
    if (structured && option.label === null) return null
    // 旧字符串数组按其已约定的顺序标签显示，不从配图位置推断选项归属。
    const label = option.label ?? String.fromCharCode(65 + index)
    if (!isOptionLabel(label) || labels.has(label)) return null
    labels.add(label)
    options.push({ label, text: option.text })
  }
  return options
}

function parseFigures(value: unknown): SnapshotFigure[] | null {
  if (!Array.isArray(value)) return null
  const figures: SnapshotFigure[] = []
  const ids = new Set<string>()
  for (const entry of value) {
    if (!isRecord(entry)
      || !isUuid(entry.artifact_id)
      || typeof entry.path !== 'string'
      || entry.path.trim().length === 0
      || (entry.role !== null && entry.role !== 'stem' && entry.role !== 'solution')
      || (entry.option_label !== null && !isOptionLabel(entry.option_label))) return null
    const id = entry.artifact_id.toLowerCase()
    if (ids.has(id)) return null
    ids.add(id)
    figures.push({
      artifact_id: entry.artifact_id,
      path: entry.path,
      role: entry.role,
      option_label: entry.option_label,
    })
  }
  return figures
}

export function parseQuestionSnapshot(value: unknown): QuestionSnapshot | null {
  if (!isRecord(value)
    || (value.question_number !== null
      && (typeof value.question_number !== 'number' || !Number.isSafeInteger(value.question_number)))
    || !isNullableText(value.subject)
    || !isNullableText(value.stage)
    || !isNullableText(value.grade)
    || !isNullableText(value.stem_text)
    || !isNullableText(value.answer_text)
    || !isOptionalNullableText(value.analysis_text)
    || !isNullableText(value.solution_text)
    || !isOptionalNullableText(value.key_point_text)
    || !isNullableText(value.notes_text)
    || (value.content_provenance !== null && !isRecord(value.content_provenance))
    || !isRecord(value.metadata)
    || !Array.isArray(value.sources)
    || !value.sources.every((source: unknown) => isRecord(source))
    || !isRecord(value.matching_basis)
    || (value.formulas !== null && !isRecord(value.formulas) && !Array.isArray(value.formulas))) return null
  const kind = QUESTION_KINDS.find((candidate) => candidate === value.question_type)
  if (!kind) return null
  const options = parseOptions(value.options_json)
  const figures = parseFigures(value.figures)
  if (options === null || figures === null) return null

  const labels = new Set(options.map((option) => option.label))
  for (const figure of figures) {
    if (figure.option_label !== null
      && (!labels.has(figure.option_label) || figure.role === 'solution')) return null
  }
  for (const option of options) {
    // option_label 是明确的关联身份；null role 不将配图重新猜成题干或解析。
    if (!option.text.trim() && !figures.some((figure) => figure.option_label === option.label)) return null
  }
  const englishQuestionKind = typeof value.english_question_kind === 'string'
    ? value.english_question_kind
    : null
  return {
    presentation: value.content_provenance?.presentation,
    questionNumber: value.question_number,
    questionType: kind,
    englishQuestionKind,
    englishKindLabel: value.subject === 'english' && englishQuestionKind
      ? englishQuestionKindLabel(englishQuestionKind)
      : null,
    englishReadingPassage: value.subject === 'english'
      ? normalizeEnglishReadingPassage(englishQuestionKind, value.english_reading_passage)
      : null,
    englishGroup: parseEnglishGroupDto(value.english_group),
    subject: value.subject,
    stage: value.stage,
    grade: value.grade,
    stem: value.stem_text,
    answer: value.answer_text,
    analysis: value.analysis_text ?? null,
    solution: value.solution_text,
    keyPoint: value.key_point_text ?? null,
    notes: value.notes_text,
    options,
    figures,
    formulas: value.formulas,
  }
}

export function hasCompleteSnapshots(paper: PaperView): boolean {
  const paperSubject = conditionsSubject(paper.conditions)
  return paper.items.every((item) => {
    const snapshot = parseQuestionSnapshot(item.snapshot)
    if (snapshot === null) return false
    if (paperSubject === 'english' || paperSubject === 'physics') {
      return snapshot.subject === paperSubject && snapshot.questionType !== 'proof'
    }
    return snapshot.subject === null || snapshot.subject === 'math'
  })
}

export function snapshotFigureUrl(
  paperId: string,
  itemId: string,
  resourceId: string,
  state: 'preview' | 'saved',
): string {
  const parent = state === 'preview' ? 'paper-composer/previews' : 'composed-papers'
  return `/api/v1/${parent}/${encodeURIComponent(paperId)}/items/${encodeURIComponent(itemId)}/figures/${encodeURIComponent(resourceId)}`
}

export function hasSnapshotFormulas(value: unknown): boolean {
  return Array.isArray(value) ? value.length > 0 : isRecord(value) && Object.keys(value).length > 0
}
