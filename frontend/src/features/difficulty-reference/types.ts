// 模块职责：难度参考批次与本人盲审的独立 snake_case 传输契约。

export const COURSE_SCOPES = ['hs_required', 'hs_required_plus_selective'] as const
export const HUMAN_GRADES = ['easy', 'medium', 'hard', 'uncertain'] as const
export const QUESTION_TYPES = ['choice', 'fill_blank', 'subjective', 'proof'] as const
export const OPTION_LABELS = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H'] as const
export const COVERAGE_AXES = ['question_type', 'knowledge', 'figures', 'multipart', 'source', 'raw_score'] as const
export const EXCLUSION_REASONS = ['uncertain', 'contaminated', 'content_error', 'solution_conflict'] as const

export type CourseScope = typeof COURSE_SCOPES[number]
export type HumanGrade = typeof HUMAN_GRADES[number]
export type QuestionType = typeof QUESTION_TYPES[number]
export type OptionLabel = typeof OPTION_LABELS[number]
export type CoverageAxis = typeof COVERAGE_AXES[number]
export type ExclusionReason = typeof EXCLUSION_REASONS[number]
export type ReviewDisposition = 'usable_development' | 'review_required'
export type ReferenceIdentity = { user_id: string; role: 'user' | 'admin' }

export interface CreateReferenceInput {
  request_key: string
  course_scope: CourseScope
}

export interface LabelInput {
  request_key: string
  entry_id: string
  content_hash: string
  expected_version: number
  grade: HumanGrade
  reason: string
  contaminated: boolean
  content_error: boolean
  solution_conflict: boolean
}

export interface BlindOption {
  label: OptionLabel | null
  text: string
}

export interface BlindFigure {
  artifact_id: string
  path: string
  role: 'stem' | 'solution' | null
  option_label: OptionLabel | null
}

export interface BlindQuestion {
  question_type: QuestionType
  course_scope: CourseScope
  stem_text: string | null
  options: BlindOption[]
  answer_text: string | null
  solution_text: string | null
  notes_text: string | null
  formulas: string[]
  figures: BlindFigure[]
}

export interface CountFields {
  requested_count: 20
  available_count: number
  actual_count: number
  shortfall_count: number
}

export interface CoverageSummary {
  axis: CoverageAxis
  candidate_strata_count: number
  covered_strata_count: number
  uncovered_strata_count: number
  unknown_candidate_count: number
  unknown_sample_count: number
}

export interface ReferenceSummary extends CountFields {
  id: string
  course_scope: CourseScope
  purpose: 'development'
  sampling_version: 'reference-v1'
  content_hash: string
  created_at: string
  coverage: CoverageSummary[]
}

export interface CreateReferenceResult extends CountFields {
  result_status: 'empty' | 'partial' | 'complete'
  reference_set: ReferenceSummary | null
}

export interface ReviewProgress {
  total: number
  reviewed: number
  unreviewed: number
  usable_development: number
  review_required: number
}

export interface LabelView {
  id: string
  version: number
  phase: 'blind'
  grade: HumanGrade
  reason: string
  contaminated: boolean
  content_error: boolean
  solution_conflict: boolean
  exclusion_reasons: ExclusionReason[]
  disposition: ReviewDisposition
  created_at: string
}

export interface BlindEntryView {
  id: string
  position: number
  question: BlindQuestion
  latest_label: LabelView | null
  label_version: number
}

export interface LabelResult {
  set_id: string
  entry_id: string
  content_hash: string
  label: LabelView
  progress: ReviewProgress
}

export interface ReferenceView {
  reference_set: ReferenceSummary
  progress: ReviewProgress
  entries: BlindEntryView[]
}

export interface ReferenceList {
  items: ReferenceSummary[]
  total: number
  page: number
  page_size: number
}
