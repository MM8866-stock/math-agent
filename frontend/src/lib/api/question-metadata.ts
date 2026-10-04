// 题目元数据只读建议与异步任务 API；人工应用在独立决策流程中完成。
import { api } from './client'

export type MetadataCourseScope = 'hs_required' | 'hs_required_plus_selective'
export type MetadataRunStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
export interface MetadataKnowledgeEntry {
  stable_id: string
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
  score: string | null
  max_score: string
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
export interface MetadataDimensionView {
  review_status: string
  applicability: string
  current_assessment: AssessmentSummary | null
  current_source: string | null
  legacy: boolean
  calibration_status: string | null
  stale: boolean
  latest_suggestion: AssessmentSummary | null
  latest_decision: DecisionSummary | null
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
  question_id: string
  version: number
  has_metadata: boolean
  legacy: boolean
  dimensions: { knowledge: MetadataDimensionView; difficulty: MetadataDimensionView }
  latest_run: MetadataRunSummary | null
  assessment_history?: AssessmentSummary[]
  decision_history?: DecisionSummary[]
}
export interface MetadataAssessmentDto {
  assessment_id: string
  source: string
  calibration_status: string | null
  difficulty_total_score: string | number | null
  difficulty_final_score: number | null
  difficulty_label: string | null
  knowledge_entries: MetadataKnowledgeEntry[] | null
  difficulty_dimensions: MetadataDimensionScore[] | null
  issues: MetadataIssue[] | null
  evidence: unknown
}
export interface MetadataRunDto {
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
