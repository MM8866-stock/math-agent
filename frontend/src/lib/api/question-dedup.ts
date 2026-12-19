// 模块职责：正式题自动化查重归并与冲突裁决前端接口模块（frontend/src/lib/api/question-dedup.ts）。
/**
 * 模块职责：封装查重概览、策略局部配置、任务触发/轮询以及冲突裁决队列的管理员接口。
 */

import { api, definedParams } from './client'

export interface DedupModelOptionDto {
  id: string
  purpose: string
  model_name: string
  provider_name: string | null
}

export interface DedupConfigDto {
  patrol_enabled: boolean
  llm_adjudication_enabled: boolean
  allow_incomplete_answer_merge: boolean
  auto_backfill_assessments: boolean
  model_binding_id: string | null
  daily_llm_limit: number
  batch_group_limit: number
  today_llm_calls: number
  last_patrol_at: string | null
  updated_at: string
}

export interface DedupConfigUpdateDto {
  patrol_enabled?: boolean
  llm_adjudication_enabled?: boolean
  allow_incomplete_answer_merge?: boolean
  auto_backfill_assessments?: boolean
  model_binding_id?: string | null
  daily_llm_limit?: number
  batch_group_limit?: number
}

export interface DedupRunDto {
  id: string
  mode: 'preview' | 'apply' | 'patrol' | string
  status: 'running' | 'succeeded' | 'failed' | string
  scanned_questions: number
  candidate_groups: number
  deterministic_merged_groups: number
  llm_adjudicated_groups: number
  llm_merged_groups: number
  archived_questions: number
  routed_to_review_groups: number
  marked_distinct_groups: number
  skipped_busy_groups: number
  summary_json: Record<string, unknown>
  error_message: string | null
  started_at: string
  finished_at: string | null
}

export interface DedupOverviewDto {
  active_math_questions: number
  awaiting_review_cases: number
  resolved_merged_cases: number
  resolved_distinct_cases: number
  cached_verdicts: number
  config: DedupConfigDto
  available_models: DedupModelOptionDto[]
  active_run: DedupRunDto | null
  recent_runs: DedupRunDto[]
}

export interface DedupCaseMemberDto {
  id: string
  question_number: number
  version: number
  question_type: string
  stage: string | null
  grade: string | null
  stem_text: string
  options_json: unknown
  answer_text: string | null
  solution_text: string | null
  notes_text: string | null
  formulas: unknown
  content_provenance: Record<string, unknown> | null
  paper_titles: string[]
  achievements: string[]
  merged_into_id: string | null
}

export interface DedupCaseItemDto {
  id: string
  cluster_key: string
  status: 'awaiting_review' | 'resolved_merged' | 'resolved_distinct' | 'stale' | string
  conflict_type: 'answer_conflict' | 'formula_conflict' | 'stem_ambiguous' | 'multi_human_conflict' | string
  question_numbers: number[]
  suggested_winner_id: string | null
  ai_summary: string | null
  evidence_json: Record<string, unknown>
  resolved_winner_id: string | null
  resolution_note: string | null
  resolved_at: string | null
  created_at: string
  members: DedupCaseMemberDto[]
}

export interface DedupCaseListDto {
  total: number
  items: DedupCaseItemDto[]
}

export interface ResolveDedupCaseDto {
  action: 'merge' | 'mark_distinct'
  winner_question_id?: string | null
  answer_text?: string | null
  solution_text?: string | null
  notes_text?: string | null
  resolution_note?: string | null
}

export interface ResolveDedupCaseResultDto {
  case_id: string
  status: string
  merge?: Record<string, unknown>
}

export async function getDedupOverview(): Promise<DedupOverviewDto> {
  const { data } = await api.get<DedupOverviewDto>('/question-dedup/overview')
  return data
}

export async function updateDedupConfig(payload: DedupConfigUpdateDto): Promise<DedupConfigDto> {
  const { data } = await api.patch<DedupConfigDto>('/question-dedup/config', payload)
  return data
}

export async function startDedupRun(mode: 'preview' | 'apply'): Promise<DedupRunDto> {
  const { data } = await api.post<DedupRunDto>('/question-dedup/runs', { mode })
  return data
}

export async function getDedupRun(runId: string): Promise<DedupRunDto> {
  const { data } = await api.get<DedupRunDto>(`/question-dedup/runs/${runId}`)
  return data
}

export async function listDedupCases(params?: {
  status?: string
  conflict_type?: string
  limit?: number
  offset?: number
}): Promise<DedupCaseListDto> {
  const { data } = await api.get<DedupCaseListDto>('/question-dedup/cases', {
    params: definedParams(params),
  })
  return data
}

export async function resolveDedupCase(
  caseId: string,
  payload: ResolveDedupCaseDto,
): Promise<ResolveDedupCaseResultDto> {
  const { data } = await api.post<ResolveDedupCaseResultDto>(`/question-dedup/cases/${caseId}/resolve`, payload)
  return data
}
