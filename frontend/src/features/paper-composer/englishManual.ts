// 模块职责：题库英语与物理手选组卷的严格准入过滤、勾选保序与条件组装，不包含跨科、证明题、非正式或合并题。

import type { QuestionDto } from '@/lib/api'

import {
  ENGLISH_QUESTION_KINDS,
  type ComposerConditions,
  type Counts,
  type EnglishGrade,
  type EnglishQuestionKind,
  type ShanghaiComposerSubject,
} from './types'
import { isComposerConditions, isEnglishGrade, isUuid } from './validation'

export type ManualExclusionReason = 'invalid_id' | 'wrong_subject' | 'non_english' | 'unsupported_type' | 'non_active' | 'merged' | 'duplicate'

export interface ManualEnglishQuestion {
  id: string
  question_number: number
  question_type: EnglishQuestionKind
}

export interface ExcludedManualQuestion {
  id: string
  question_number: number
  reason: ManualExclusionReason
}

export interface ManualEnglishSelection {
  eligible: ManualEnglishQuestion[]
  excluded: ExcludedManualQuestion[]
  counts: Counts
}

function isEnglishQuestionKind(value: unknown): value is EnglishQuestionKind {
  return ENGLISH_QUESTION_KINDS.some((kind) => kind === value)
}

function isMergedQuestion(question: QuestionDto): boolean {
  const mergedInto = (question as { merged_into_id?: unknown }).merged_into_id
  return mergedInto !== undefined && mergedInto !== null && mergedInto !== ''
}

export function classifyManualEnglishQuestions(
  orderedQuestions: readonly QuestionDto[],
  subject: ShanghaiComposerSubject = 'english',
): ManualEnglishSelection {
  const eligible: ManualEnglishQuestion[] = []
  const excluded: ExcludedManualQuestion[] = []
  const counts: Counts = { choice: 0, fill_blank: 0, subjective: 0, proof: 0 }
  const seen = new Set<string>()

  for (const question of orderedQuestions) {
    if (!isUuid(question.id)) {
      excluded.push({ id: question.id, question_number: question.question_number, reason: 'invalid_id' })
      continue
    }
    const lower = question.id.toLowerCase()
    if (seen.has(lower)) {
      excluded.push({ id: question.id, question_number: question.question_number, reason: 'duplicate' })
      continue
    }
    seen.add(lower)

    if (question.subject !== subject) {
      excluded.push({
        id: question.id,
        question_number: question.question_number,
        reason: subject === 'english' ? 'non_english' : 'wrong_subject',
      })
      continue
    }
    if (!isEnglishQuestionKind(question.question_type)) {
      excluded.push({ id: question.id, question_number: question.question_number, reason: 'unsupported_type' })
      continue
    }
    if (question.quality_status !== 'active') {
      excluded.push({ id: question.id, question_number: question.question_number, reason: 'non_active' })
      continue
    }
    if (isMergedQuestion(question)) {
      excluded.push({ id: question.id, question_number: question.question_number, reason: 'merged' })
      continue
    }

    eligible.push({
      id: question.id,
      question_number: question.question_number,
      question_type: question.question_type,
    })
    counts[question.question_type] += 1
  }

  return { eligible, excluded, counts }
}

export function buildManualEnglishConditions(
  grade: EnglishGrade | null,
  eligible: readonly ManualEnglishQuestion[],
  subject: ShanghaiComposerSubject = 'english',
): ComposerConditions | null {
  if (!isEnglishGrade(grade) || eligible.length < 1 || eligible.length > 200) return null
  const counts: Counts = { choice: 0, fill_blank: 0, subjective: 0, proof: 0 }
  const questionIds: string[] = []
  const seen = new Set<string>()
  for (const item of eligible) {
    if (!isUuid(item.id)) return null
    const lower = item.id.toLowerCase()
    if (seen.has(lower)) return null
    seen.add(lower)
    questionIds.push(item.id)
    counts[item.question_type] += 1
  }
  const conditions: ComposerConditions = {
    subject,
    grade,
    knowledge_mode: 'all',
    taxonomy_version_id: null,
    knowledge_ids: [],
    difficulty: 'any',
    counts,
    question_ids: questionIds,
  }
  return isComposerConditions(conditions) ? conditions : null
}
