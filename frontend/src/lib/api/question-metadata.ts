// 题目元数据只读建议与异步任务 API；人工应用在独立决策流程中完成。
import { api } from './client'

export type MetadataCourseScope = 'hs_required' | 'hs_required_plus_selective'
export type MetadataRunStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
export interface MetadataKnowledgeEntry {
  stable_id: string
  name?: string | null
  category: string
  role: string
  sub_question?: string | null
  evidence?: Array<{ type: string; ref: string }>
}
export interface MetadataDimensionScore {
  key: string
  name: string
  level: string | null
  uncertain: boolean
  score: string | number | null
  max_score: string | number | null
  evidence_type: string | null
  evidence_ref: string | null
  note: string | null
}
export interface MetadataIssue { type: string; severity: string; reason: string; action: string }
export interface AssessmentSummary {
  id: string
  source: string
  created_at: string
  question_version: number
  input_hash: string
  calibration_status: string | null
  legacy: boolean
  run_id: string | null
  parent_assessment_id: string | null
  difficulty_scheme?: string | null
  difficulty_total_score: string | number | null
  difficulty_final_score: number | null
  difficulty_label: string | null
  issues: MetadataIssue[] | null
}
export interface DecisionSummary {
  id: string
  dimension: string
  action: string
  assessment_id: string | null
  operator_id: string | null
  reason: string | null
  question_version: number
  created_at: string
}
export interface MetadataDifficultyView {
  scheme?: string | null
  dimensions: MetadataDimensionScore[] | null
  total_score: string | number | null
  final_score: number | null
  label: string | null
  uncertain_dimensions: string[] | null
}
export interface MetadataDimensionView {
  review_status: string
  applicability: string
  current_assessment: AssessmentSummary | null
  current_source: string | null
  legacy: boolean
  calibration_status: string | null
  stale: boolean
  fresh_suggestion?: boolean
  auto_filled?: boolean
  latest_suggestion: AssessmentSummary | null
  latest_decision: DecisionSummary | null
  /** 仅知识点维度返回当前条目的投影。 */
  entries?: MetadataKnowledgeEntry[] | null
  /** 仅来自当前知识点评估，不与其他轮次或人工修订混用。 */
  methods?: Array<{ stable_id?: string; name?: string | null; sub_question?: string | null; evidence_refs?: string[] }> | null
  /** 仅难度维度返回当前难度明细；总分或档位由后端计算，前端不可编辑。 */
  difficulty?: MetadataDifficultyView | null
}
export interface MetadataRunSummary {
  id: string
  status: MetadataRunStatus
  course_scope: MetadataCourseScope
  created_at: string
  error_code: string | null
  stop_reason: string | null
}
export interface QuestionMetadataDto {
  analysis_enabled?: boolean
  question_id: string
  version: number
  has_metadata: boolean
  legacy: boolean
  dimensions: { knowledge: MetadataDimensionView; difficulty: MetadataDimensionView }
  latest_run: MetadataRunSummary | null
  generated_with_solution?: boolean
  generated_course_scope?: MetadataCourseScope | null
  assessment_history?: AssessmentSummary[]
  decision_history?: DecisionSummary[]
}
export interface MetadataAssessmentDto {
  assessment_id: string
  source: string
  calibration_status: string | null
  difficulty_scheme?: string | null
  difficulty_total_score: string | number | null
  difficulty_final_score: number | null
  difficulty_label: string | null
  knowledge_entries: MetadataKnowledgeEntry[] | null
  difficulty_dimensions: MetadataDimensionScore[] | null
  issues: MetadataIssue[] | null
  evidence: unknown
}
export interface MetadataRunDto {
  created_at?: string
  finished_at?: string | null
  run_id: string
  question_id: string
  status: MetadataRunStatus
  course_scope: MetadataCourseScope
  question_version: number
  error_code: string | null
  error_message: string | null
  stop_reason: string | null
  budget: { max_calls: number; used_calls: number; remaining_calls: number }
  assessment: MetadataAssessmentDto | null
}
export interface MetadataRunAcceptedDto {
  question_id: string
  run_id: string
  status: MetadataRunStatus
  reused: boolean
  dispatched: boolean
}
const questionPath = (id: string) => `/questions/${encodeURIComponent(id)}`
export async function getQuestionMetadata(id: string, signal?: AbortSignal) {
  return (await api.get<QuestionMetadataDto>(`${questionPath(id)}/metadata`, { signal })).data
}
export async function getQuestionMetadataRun(id: string, runId: string, signal?: AbortSignal) {
  return (await api.get<MetadataRunDto>(`${questionPath(id)}/metadata-runs/${encodeURIComponent(runId)}`, { signal })).data
}
export async function createQuestionMetadataRun(id: string, payload: {
  question_version: number; course_scope: MetadataCourseScope; idempotency_key: string
}, signal?: AbortSignal) {
  return (await api.post<MetadataRunAcceptedDto>(`${questionPath(id)}/metadata-runs`, payload, { signal })).data
}
export async function cancelQuestionMetadataRun(id: string, runId: string, signal?: AbortSignal) {
  return (await api.post<{ run_id: string; question_id: string; status: MetadataRunStatus; cancelled: boolean }>(
    `${questionPath(id)}/metadata-runs/${encodeURIComponent(runId)}/cancel`, {}, { signal },
  )).data
}

/** 目录版本摘要：人工修正知识点时用于确认可选标准 ID 的来源。 */
export interface MetadataTaxonomyDto {
  version_id: string
  version_key: string
  title: string
  content_hash: string
  course_scopes: string[]
  entry_count: number
  status: string
  published_at: string | null
}
export interface MetadataTaxonomyEntryDto {
  stable_id: string
  name: string
  category: string
  parent_stable_id: string | null
  course_scope: string | null
  aliases: string[] | null
  description: string | null
}
export interface MetadataTaxonomyEntriesDto {
  version_id: string
  version_key: string
  page: number
  page_size: number
  total: number
  items: MetadataTaxonomyEntryDto[]
}
/** 替换知识点时提交的条目；证据是 [{type, ref}]，不是 evidence_refs。 */
export interface MetadataKnowledgeEntryInput {
  stable_id: string
  role: 'core' | 'tool' | 'auxiliary'
  sub_question?: string | null
  evidence: Array<{ type: string; ref: string }>
}
/** 难度替换按维度 key 提交等级或 uncertain；总分或档位由后端规则重算，前端不可编辑。 */
export type MetadataDifficultyLevelsInput = Record<string, {
  level?: string
  uncertain?: boolean
  evidence_type?: string | null
  evidence_ref?: string | null
  note?: string | null
}>
export interface MetadataDecisionItemInput {
  dimension: 'knowledge' | 'difficulty'
  action: 'confirm' | 'replace' | 'skip'
  assessment_id?: string | null
  reason?: string | null
  knowledge_entries?: MetadataKnowledgeEntryInput[] | null
  difficulty_levels?: MetadataDifficultyLevelsInput | null
}
export interface MetadataDecisionPayload {
  question_version: number
  decisions: MetadataDecisionItemInput[]
}
export async function getCurrentMetadataTaxonomy(signal?: AbortSignal) {
  return (await api.get<MetadataTaxonomyDto>('/metadata/taxonomies/current', { signal })).data
}
export async function listMetadataTaxonomyEntries(versionId: string, params: {
  keyword?: string; parent?: string; category?: string; page?: number; page_size?: number
}, signal?: AbortSignal) {
  return (await api.get<MetadataTaxonomyEntriesDto>(
    `/metadata/taxonomies/${encodeURIComponent(versionId)}/entries`,
    { params, signal },
  )).data
}
export async function postQuestionMetadataDecisions(
  id: string, payload: MetadataDecisionPayload, signal?: AbortSignal,
) {
  return (await api.post<QuestionMetadataDto>(`${questionPath(id)}/metadata-decisions`, payload, { signal })).data
}
