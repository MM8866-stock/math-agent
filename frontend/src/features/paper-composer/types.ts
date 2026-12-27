// 模块职责：私有条件组卷的固定 API 契约与独立操作状态。

import type { MetadataTaxonomyDto, MetadataTaxonomyEntryDto } from '@/lib/api/question-metadata'

export const COMPOSER_SUBJECTS = ['math', 'english', 'physics'] as const
export type ComposerSubject = (typeof COMPOSER_SUBJECTS)[number]
export const SHANGHAI_ROLLOUT_COMPOSER_SUBJECTS = ['english', 'physics'] as const
export type ShanghaiComposerSubject = (typeof SHANGHAI_ROLLOUT_COMPOSER_SUBJECTS)[number]
export const ENGLISH_GRADES = ['高一', '高二', '高三'] as const
export type EnglishGrade = (typeof ENGLISH_GRADES)[number]
export const ENGLISH_QUESTION_KINDS = ['choice', 'fill_blank', 'subjective'] as const
export type EnglishQuestionKind = (typeof ENGLISH_QUESTION_KINDS)[number]
export const QUESTION_KINDS = ['choice', 'fill_blank', 'subjective', 'proof'] as const
export type QuestionKind = (typeof QUESTION_KINDS)[number]
export const COMPOSER_DIFFICULTIES = ['any', 'estimated_easy', 'estimated_medium', 'estimated_hard'] as const
export type ComposerDifficulty = (typeof COMPOSER_DIFFICULTIES)[number]
export type ComposerDifficultyOptions = ['any'] | [...typeof COMPOSER_DIFFICULTIES]
export type ResultStatus = 'complete' | 'partial' | 'empty'

export interface Counts {
  choice: number
  fill_blank: number
  subjective: number
  proof: number
}

export interface ComposerConditions {
  subject?: ComposerSubject
  grade?: EnglishGrade | null
  knowledge_mode: 'all' | 'selected'
  taxonomy_version_id: string | null
  knowledge_ids: string[]
  difficulty: ComposerDifficulty
  counts: Counts
  question_ids?: string[]
  exclude_student_id?: string | null
}

export interface GenerateInput {
  request_key: string
  conditions: ComposerConditions
}

export interface SaveInput {
  title: string
  preview_hash: string
}

export interface CountRow {
  requested: number
  available: number
  actual: number
  shortfall: number
}

export interface PaperItemView {
  id: string
  position: number
  snapshot_id: string
  source_question_id: string
  source_available: boolean
  snapshot: Record<string, unknown>
}

export interface PaperSummaryView {
  id: string
  state: 'preview' | 'saved'
  result_status: 'complete' | 'partial'
  title: string | null
  conditions: ComposerConditions
  counts: Record<QuestionKind, CountRow>
  preview_hash: string
  created_at: string
  expires_at: string | null
  saved_at: string | null
}

export interface PaperView extends PaperSummaryView {
  items: PaperItemView[]
}

export interface SnapshotQuestionProps {
  paperId: string
  item: PaperItemView
  state: 'preview' | 'saved'
  subject?: ComposerSubject
}

export interface GenerationResult {
  result_status: ResultStatus
  counts: Record<QuestionKind, CountRow>
  preview: PaperView | null
}

export interface PaperListView {
  items: PaperSummaryView[]
  total: number
  page: number
  page_size: number
}

export interface ComposerOptions {
  subject: ComposerSubject
  stage: 'high_school'
  question_types: QuestionKind[]
  limits: { per_type_min: number; per_type_max: number; total_min: number; total_max: number }
  taxonomies: Array<{ taxonomy: MetadataTaxonomyDto; entries: MetadataTaxonomyEntryDto[] }>
  difficulty_options: ComposerDifficultyOptions
  scales: []
}

export interface ComposerIdentity {
  user_id: string
  role: 'user' | 'admin'
}

export interface GenerationOperation {
  seq: number
  conditionKey: string
  requestKey: string
}

export interface PendingSave {
  paperId: string
  body: SaveInput
}

export interface SaveOperation extends PendingSave {
  seq: number
}

export interface ComposerState {
  draft: ComposerConditions
  draftConditionKey: string
  requestSeq: number
  generation: GenerationOperation | null
  lastGeneration: GenerationOperation | null
  preview: PaperView | null
  previewConditionKey: string | null
  resultConditionKey: string | null
  resultStatus: ResultStatus | null
  counts: GenerationResult['counts'] | null
  saveSeq: number
  save: SaveOperation | null
  pendingSave: PendingSave | null
  invalidPreviewId: string | null
  error: string | null
}

export type ComposerEvent =
  | { type: 'draftChanged'; conditions: ComposerConditions }
  | { type: 'subjectChanged'; conditions: ComposerConditions }
  | { type: 'generationStarted'; seq: number; conditionKey: string; requestKey: string }
  | { type: 'generationSucceeded'; seq: number; conditionKey: string; result: GenerationResult }
  | { type: 'generationFailed'; seq: number; error: string }
  | { type: 'saveStarted'; seq: number; paperId: string; body: SaveInput }
  | { type: 'saveRetryStarted'; seq: number; paperId: string; body: SaveInput }
  | { type: 'saveSucceeded'; seq: number; paperId: string; saved: PaperView }
  | { type: 'saveFailed'; seq: number; paperId: string; error: string }
  | { type: 'previewRestored'; conditionKey: string; paper: PaperView; pendingSave?: PendingSave | null }
  | { type: 'previewInvalidated'; paperId: string; error: string }

export interface ComposerRecovery {
  version: 1
  draft: ComposerConditions
  generation: GenerateInput | null
  previewId: string | null
  pendingSave: PendingSave | null
}

export interface RecoveryClient {
  getPaper(id: string, signal?: AbortSignal): Promise<PaperView>
  getPreview(id: string, signal?: AbortSignal): Promise<PaperView>
}

export type RecoveryResult =
  | { status: 'restored'; paper: PaperView; record: ComposerRecovery }
  | { status: 'pending'; record: ComposerRecovery }
  | { status: 'invalid'; reason: 'forbidden' | 'expired' | 'missing' }
  | { status: 'unknown'; record: ComposerRecovery }
  | { status: 'network'; record: ComposerRecovery }
