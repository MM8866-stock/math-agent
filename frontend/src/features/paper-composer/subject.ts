// 模块职责：统一数学与上海高中英语组卷的学科元数据、默认草稿与题型展示名称。

import {
  ENGLISH_QUESTION_KINDS,
  QUESTION_KINDS,
  type ComposerConditions,
  type ComposerSubject,
  type QuestionKind,
} from './types'

export const MATH_QUESTION_KIND_LABELS: Record<QuestionKind, string> = {
  choice: '选择题',
  fill_blank: '填空题',
  subjective: '解答题',
  proof: '证明题',
}

export const ENGLISH_QUESTION_KIND_LABELS: Record<(typeof ENGLISH_QUESTION_KINDS)[number], string> = {
  choice: '选择题',
  fill_blank: '填空题',
  subjective: '综合题（含整组语篇）',
}

export function conditionsSubject(conditions: { subject?: unknown }): ComposerSubject {
  return conditions.subject === 'english' ? 'english' : 'math'
}

export function initialDraftForSubject(subject: ComposerSubject): ComposerConditions {
  if (subject === 'english') {
    return {
      subject: 'english',
      grade: null,
      knowledge_mode: 'all',
      taxonomy_version_id: null,
      knowledge_ids: [],
      difficulty: 'any',
      counts: { choice: 5, fill_blank: 5, subjective: 2, proof: 0 },
    }
  }
  return {
    knowledge_mode: 'all',
    taxonomy_version_id: null,
    knowledge_ids: [],
    difficulty: 'any',
    counts: { choice: 5, fill_blank: 5, subjective: 2, proof: 0 },
  }
}

export function questionKindsForSubject(subject: ComposerSubject): readonly QuestionKind[] {
  return subject === 'english' ? ENGLISH_QUESTION_KINDS : QUESTION_KINDS
}

export function questionKindLabel(kind: QuestionKind, subject: ComposerSubject = 'math'): string {
  if (subject === 'english') {
    return kind === 'proof' ? ENGLISH_QUESTION_KIND_LABELS.subjective : ENGLISH_QUESTION_KIND_LABELS[kind]
  }
  return MATH_QUESTION_KIND_LABELS[kind]
}

export function paperScopeBadge(conditions: Pick<ComposerConditions, 'subject' | 'grade'>): string {
  if (conditionsSubject(conditions) === 'english') {
    return conditions.grade ? `上海高中英语 · ${conditions.grade}` : '上海高中英语'
  }
  return '高中数学'
}
