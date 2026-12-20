// 模块职责：统一数学、上海高中英语与上海高中物理组卷的学科元数据、默认草稿与题型展示名称。

import {
  ENGLISH_QUESTION_KINDS,
  QUESTION_KINDS,
  type ComposerConditions,
  type ComposerSubject,
  type QuestionKind,
  type ShanghaiComposerSubject,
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

export const PHYSICS_QUESTION_KIND_LABELS: Record<(typeof ENGLISH_QUESTION_KINDS)[number], string> = {
  choice: '选择题',
  fill_blank: '填空题',
  subjective: '实验与计算综合题',
}

export function isShanghaiComposerSubject(subject: unknown): subject is ShanghaiComposerSubject {
  return subject === 'english' || subject === 'physics'
}

export function conditionsSubject(conditions: { subject?: unknown }): ComposerSubject {
  if (conditions.subject === 'english') return 'english'
  if (conditions.subject === 'physics') return 'physics'
  return 'math'
}

export function composerSubjectShortLabel(subject: ComposerSubject): string {
  if (subject === 'english') return '英语'
  if (subject === 'physics') return '物理'
  return '数学'
}

export function composerSubjectTitle(subject: ComposerSubject): string {
  if (subject === 'english') return '上海高中英语'
  if (subject === 'physics') return '上海高中物理'
  return '高中数学'
}

export function initialDraftForSubject(subject: ComposerSubject): ComposerConditions {
  if (isShanghaiComposerSubject(subject)) {
    return {
      subject,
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
  return isShanghaiComposerSubject(subject) ? ENGLISH_QUESTION_KINDS : QUESTION_KINDS
}

export function questionKindLabel(kind: QuestionKind, subject: ComposerSubject = 'math'): string {
  if (subject === 'english') {
    return kind === 'proof' ? ENGLISH_QUESTION_KIND_LABELS.subjective : ENGLISH_QUESTION_KIND_LABELS[kind]
  }
  if (subject === 'physics') {
    return kind === 'proof' ? PHYSICS_QUESTION_KIND_LABELS.subjective : PHYSICS_QUESTION_KIND_LABELS[kind]
  }
  return MATH_QUESTION_KIND_LABELS[kind]
}

export function paperScopeBadge(conditions: Pick<ComposerConditions, 'subject' | 'grade'>): string {
  const subject = conditionsSubject(conditions)
  if (isShanghaiComposerSubject(subject)) {
    const title = composerSubjectTitle(subject)
    return conditions.grade ? `${title} · ${conditions.grade}` : title
  }
  return '高中数学'
}
