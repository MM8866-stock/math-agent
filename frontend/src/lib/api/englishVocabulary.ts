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
