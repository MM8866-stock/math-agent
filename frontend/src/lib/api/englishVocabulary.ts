import { api, definedParams } from './client'
import type { PaginatedResponse } from './types'

export interface Candidate {
  kind: 'word' | 'collocation'
  key: string
  display: string
  pos: 'NOUN' | 'VERB' | 'ADJ' | 'ADV' | null
  exact: boolean
  question_count: number
}

export interface Example {
  question_id: string
  question_number: number
  english_question_kind: string | null
  reading_passage: string | null
  sentence_index: number
  text: string
  hits: { char_start: number; char_end: number; position: 'tested' | 'context'; segment_role: string }[]
  sources: {
    paper_id: string
    paper_title: string
    exam_year: number | null
    exam_type: string | null
    region: string | null
    question_no: string | null
    source_order: number
  }[]
}

export type Results = PaginatedResponse<Example> & {
  paper_count: number
  question_count: number
  occurrence_count: number
  tested_count: number
  context_count: number
  years: number[]
}

export async function suggest(q: string, signal: AbortSignal) {
  return (await api.get<Candidate[]>('/english-vocabulary/suggestions', { params: { q }, signal })).data
}

export async function examples(term: Candidate, filters: {
  year: string; english_question_kind: string; position: string; sort: string; page: number
}, signal: AbortSignal) {
  const query = term.kind === 'word' ? { lemma: term.key, pos: term.pos } : { collocation_key: term.key }
  return (await api.get<Results>('/english-vocabulary/examples', {
    params: definedParams({ ...query, ...filters }), signal,
  })).data
}

export type DictionaryKind = 'words' | 'collocations'

export interface RankingScope {
  year_from: string
  year_to: string
  english_question_kind: string
}

export type ExcludeLevel = 'none' | 'primary' | 'junior'
export type CurriculumLevel = 'primary' | 'junior' | 'senior_required' | 'senior_elective' | 'unlisted'
export type CurriculumSource = 'default' | 'manual' | 'inherited'

export type Metric = 'papers' | 'questions' | 'occurrences' | 'tested'
export type SortState = { sort_by: Metric | 'alphabetical'; sort_dir: 'asc' | 'desc' }
type Ranges = Partial<Record<`${'min' | 'max'}_${Metric}`, string>>

export interface RankingFilters extends RankingScope, SortState, Ranges {
  exclude_level: ExcludeLevel
  page_size: number
  prefix: string
  tested_only: boolean
  pos: string
  category: string
  include: string
  page: number
}

export interface RankingSummary {
  pending_question_count?: number
  ungraded_collocation_count?: number
  unclassified_question_count?: number
  excluded_count: number
  paper_count: number
  question_count: number
  analyzer_version: number
  versions: number[]
  years: number[]
  categories: Record<string, string>
}

export interface UnclassifiedQuestionItem {
  question_id: string
  question_number: number
  english_question_kind: string | null
  stem_preview: string
  sources: Example['sources']
}

export interface UnclassifiedQuestions {
  items: UnclassifiedQuestionItem[]
  total: number
  page: number
  page_size: number
  by_kind: Record<string, number>
}

export type Frequency = {
  paper_count: number
  question_count: number
  total_count: number
  tested_count: number
}

export type CollocationVerdict = 'gaokao' | 'rare'
export type CollocationGradeSource = 'model' | 'manual'
export type OverrideSource = 'default' | 'manual'

export type RankingRow = Frequency & (
  {
    headword: string
    curriculum_level: CurriculumLevel
    curriculum_source?: OverrideSource
    derived_count: number
    members: string[]
    // 仅当词头在当前排除档位下被剔除时给出存活主代表词。
    representative?: string | null
  }
  | {
    collocation_key: string
    display: string
    category: string
    gloss: string
    verdict?: CollocationVerdict | null
    grade_source?: CollocationGradeSource | null
  }
)

export interface CurriculumOverrideView {
  lemma: string
  curriculum_level: CurriculumLevel
  curriculum_source: OverrideSource
}

export interface FamilyOverrideView {
  lemma: string
  headword: string
  family_source: OverrideSource
}

export interface CollocationGradeView {
  collocation_key: string
  verdict: CollocationVerdict | null
  grade_source: CollocationGradeSource | null
}

export function getScope(scope: RankingScope, signal: AbortSignal) {
  return api.get<RankingSummary>('/english-vocabulary/summary', { params: definedParams({ ...scope }), signal })
}

export function getUnclassifiedQuestions(filters: RankingScope & { page: number; page_size: number }, signal: AbortSignal) {
  return api.get<UnclassifiedQuestions>('/english-vocabulary/unclassified', {
    params: definedParams({ ...filters }), signal,
  })
}

export async function setCollocationGrade(collocation_key: string, verdict: CollocationVerdict) {
  return (await api.put<CollocationGradeView>('/english-vocabulary/collocations/grade', { collocation_key, verdict })).data
}

export async function resetCollocationGrade(collocation_key: string) {
  return (await api.delete<CollocationGradeView>('/english-vocabulary/collocations/grade', { params: { collocation_key } })).data
}

export async function setCurriculumOverride(lemma: string, curriculum_level: CurriculumLevel) {
  return (await api.put<CurriculumOverrideView>('/english-vocabulary/curriculum-override', { lemma, curriculum_level })).data
}

export async function resetCurriculumOverride(lemma: string) {
  return (await api.delete<CurriculumOverrideView>('/english-vocabulary/curriculum-override', { params: { lemma } })).data
}

export async function setFamilyOverride(lemma: string, headword: string) {
  return (await api.put<FamilyOverrideView>('/english-vocabulary/families/override', { lemma, headword })).data
}

export async function resetFamilyOverride(lemma: string) {
  return (await api.delete<FamilyOverrideView>('/english-vocabulary/families/override', { params: { lemma } })).data
}

function rankingParams(kind: DictionaryKind, filters: RankingFilters) {
  const { pos, category, include, exclude_level, ...common } = filters
  return definedParams({ ...common, ...(kind === 'words' ? { pos, exclude_level } : { category, include }) })
}

export type RankingPage = PaginatedResponse<RankingRow> & { excluded_count?: number }

function rankingPath(kind: DictionaryKind) {
  return '/english-vocabulary/' + (kind === 'words' ? 'families' : kind)
}

export function getRanking(kind: DictionaryKind, filters: RankingFilters, signal: AbortSignal) {
  return api.get<RankingPage>(rankingPath(kind), {
    params: rankingParams(kind, filters), signal,
  })
}

export async function exportRanking(kind: DictionaryKind, filters: RankingFilters) {
  const { data } = await api.get<Blob>(rankingPath(kind), {
    params: { ...rankingParams(kind, filters), format: 'csv' }, responseType: 'blob',
  })
  downloadCsv(data, kind === 'words' ? '英语词族词频.csv' : '英语固定搭配词频.csv')
}

function downloadCsv(data: Blob, filename: string) {
  const url = URL.createObjectURL(data)
  try {
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    link.click()
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
}

export type FamilyFilters = RankingScope & { tested_only: boolean; category: string; exclude_level: ExcludeLevel }
export type FamilyMember = Frequency & {
  lemma: string; pos: NonNullable<Candidate['pos']>; derived_from: string | null; evidence: string[]
  curriculum_level: CurriculumLevel; curriculum_source?: CurriculumSource; family_source?: OverrideSource
  surface_forms: string[]; excluded?: boolean
  // 审计确认的原卷错拼。题面保持原文，频次照常计入。
  misspelling?: { correct_form: string; reason: string; source: string } | null
}
export type FamilyDetail = Frequency & {
  paper_total: number
  headword: string; curriculum_level: CurriculumLevel; curriculum_source?: OverrideSource; years: Record<string, number>
  members: FamilyMember[]; collocations: Extract<RankingRow, { collocation_key: string }>[]
}

function familyPath(head: string) {
  return '/english-vocabulary/families/' + encodeURIComponent(head)
}

export function getFamily(head: string, filters: FamilyFilters, signal: AbortSignal) {
  return api.get<FamilyDetail>(familyPath(head), { params: definedParams({ ...filters }), signal })
}

export async function exportFamily(head: string, filters: FamilyFilters, table: 'members' | 'collocations') {
  const { data } = await api.get<Blob>(familyPath(head), {
    params: definedParams({ ...filters, export: table }), responseType: 'blob',
  })
  downloadCsv(data, head + (table === 'members' ? '-成员.csv' : '-搭配.csv'))
}
