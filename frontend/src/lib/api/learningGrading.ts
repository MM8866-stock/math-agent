import { api } from './client'

/** 五类错因；未作答由 status=blank 表示。 */
export type ErrorCause = 'concept' | 'method' | 'calculation' | 'reading' | 'incomplete'

export interface GradeItem {
  key: string | null
  number: string
  stem: string
  kind: 'choice' | 'fill_blank' | 'subjective' | 'proof' | 'unknown'
  answer: string | null
  reference: string | null
  reference_source: 'paper' | 'model' | 'none'
  knowledge_source: 'paper' | 'model' | 'none'
  full_score: number | null
  score: number | null
  status: 'correct' | 'partial' | 'incorrect' | 'blank' | 'uncertain'
  diagnosis: string
  advice: string
  knowledge: string[]
  /** 知识目录编号，统计用；历史结果和关联标准卷但无目录证据时为空。 */
  knowledge_ids: string[]
  /** 只出现在错、部分对与待复核的题上；历史结果为 null，显示未分类。 */
  error_cause: ErrorCause | null
  pitfall_ids: string[]
  pitfalls: string[]
  page: number | null
  source: 'rule' | 'model' | 'review' | 'manual'
}

export interface GradingSummary {
  id: string
  version: number
  /** uploading、submitted、queued、returned 只出现在学生端上传的记录上。 */
  status: 'uploading' | 'submitted' | 'queued' | 'processing' | 'ready' | 'failed' | 'returned' | 'confirmed'
  paper_id: string | null
  paper_title: string | null
  exam_id: string | null
  exam_name: string | null
  created_at: string
  error: string | null
  page_count: number
  /** 仅学生端上传填写。 */
  work_kind: 'homework' | 'test' | null
  work_date: string | null
  work_title: string | null
  /** 老师发布给学生端的时间，未发布时学生看不到结果。 */
  published_at: string | null
  return_note: string | null
  task_id?: string | null
  paper_mode?: PaperMode | null
  page_roles?: PageRole[] | null
  completeness?: Completeness
  date_estimated?: boolean
}

export type PaperMode = 'full_shanghai' | 'obj_drill' | 'subj_drill' | 'custom'
export type PageRole = 'question' | 'answer' | 'extra'
export type Completeness = 'complete' | 'partial_reference'

export type GradingRun = GradingSummary & { items: GradeItem[] }

export interface GradeEdit {
  index: number
  answer: string | null
  full_score: number | null
  manual_score: number | null
  note: string | null
  /** 人工判为错或部分对时必填，判对或空白时服务端清除。 */
  error_cause: ErrorCause | null
}

export interface GradeExamInput {
  name: string
  subject: string
  category: string
  exam_date: string
  paper_mode?: PaperMode | null
}

const collection = (studentId: string) => `/learning/students/${encodeURIComponent(studentId)}/gradings`
const record = (studentId: string, id: string) => `${collection(studentId)}/${encodeURIComponent(id)}`

export async function listGradings(studentId: string, signal?: AbortSignal) {
  return (await api.get<GradingSummary[]>(collection(studentId), { signal })).data
}

export async function getGrading(studentId: string, id: string, signal?: AbortSignal) {
  return (await api.get<GradingRun>(record(studentId, id), { signal })).data
}

function sheetUpload(file: File | null) {
  if (!file) return { extension: undefined, headers: undefined }
  const extension = file.name.match(/\.([a-z0-9]+)$/i)?.[1].toLowerCase() ?? 'invalid'
  const mime = extension === 'pdf' ? 'application/pdf' : extension === 'png' ? 'image/png' : 'image/jpeg'
  return { extension, headers: { 'Content-Type': file.type || mime } }
}

// 原始文件直接传输，避免把学生姓名等原文件名写进请求地址或日志。
export async function startGrading(
  studentId: string, { requestId, file, paperId }: { requestId: string, file: File | null, paperId: string | null },
) {
  const { extension, headers } = sheetUpload(file)
  return (await api.post<GradingRun>(collection(studentId), file, {
    params: { request_id: requestId, paper_id: paperId ?? undefined, extension },
    headers,
    timeout: 120_000,
  })).data
}

export async function previewGrading(studentId: string, id: string, file: File, signal: AbortSignal) {
  const { extension, headers } = sheetUpload(file)
  return (await api.post<string[]>(`${record(studentId, id)}/preview`, file, {
    params: { extension }, headers, signal, timeout: 120_000,
  })).data
}

export async function reviseGrading(studentId: string, id: string, version: number, edits: GradeEdit[]) {
  return (await api.patch<GradingRun>(record(studentId, id), { version, edits })).data
}

export async function confirmGrading(studentId: string, id: string, version: number, exam: GradeExamInput) {
  return (await api.post<GradingRun>(`${record(studentId, id)}/confirm`, { version, ...exam })).data
}

export async function discardGrading(studentId: string, id: string, version: number) {
  await api.delete(record(studentId, id), { params: { version } })
}

/** 学生上传进入排队批改；可重复触发，每次调用一次模型。 */
export async function gradeWork(studentId: string, id: string, version: number) {
  return (await api.post<GradingRun>(`${record(studentId, id)}/grade`, { version })).data
}

export async function publishWork(studentId: string, id: string, version: number) {
  return (await api.post<GradingRun>(`${record(studentId, id)}/publish`, { version })).data
}

export async function withdrawWork(studentId: string, id: string, version: number) {
  return (await api.delete<GradingRun>(`${record(studentId, id)}/publish`, { params: { version } })).data
}

export async function returnWork(studentId: string, id: string, version: number, note: string) {
  return (await api.post<GradingRun>(`${record(studentId, id)}/return`, { version, note })).data
}

/** 学生端留存的照片，按页序返回 JPEG data URL。 */
export async function storedPages(studentId: string, id: string, signal: AbortSignal) {
  return (await api.get<string[]>(`${record(studentId, id)}/pages`, { signal, timeout: 120_000 })).data
}

export async function pendingWorks(signal?: AbortSignal) {
  return (await api.get<{ student_id: string, count: number }[]>('/learning/pending-works', { signal })).data
}

export type SummaryRange = '30d' | '90d' | 'all'

export interface LearningSummary {
  range: SummaryRange
  works: number
  judged: number
  correct: number
  partial: number
  incorrect: number
  blank: number
  /** 五类错因与 unclassified 对应的错题数，只统计判为错或部分对的题。 */
  causes: Partial<Record<ErrorCause | 'unclassified', number>>
  weak: { id: string, name: string, chapter: { id: string, name: string }, wrong: number, total: number }[]
}

/** 与学生端“我的分析”同一份统计，只计已发布给学生的上传。 */
export async function studentSummary(studentId: string, range: SummaryRange, signal: AbortSignal) {
  return (await api.get<LearningSummary>(`/learning/students/${encodeURIComponent(studentId)}/summary`, {
    params: { range }, signal,
  })).data
}

export type MasteryStatus = 'todo' | 'corrected' | 'mastered'
export type MistakeSourceKind = 'homework' | 'test' | 'exam'
export type TopicHealthStatus = 'stubborn' | 'emerging' | 'improving' | 'stable' | 'low_sample'
export type SlotZoneKey = 'basic_obj' | 'mid_obj' | 'hard_obj' | 'core_subj' | 'hard_subj_early' | 'hard_subj_final'
export type SlotTier = 'base' | 'sprint' | 'stretch'
export type SlotStability = 'stable' | 'volatile' | 'weak'

export interface TopicRef {
  id: string
  name: string
}

export interface MistakeFigure {
  artifact_id: string
  path: string
  role: string | null
}

export interface MistakeItem {
  work_id: string
  work_title: string | null
  work_kind: 'homework' | 'test' | null
  work_date: string
  page_count: number
  index: number
  number: string
  stem: string
  answer: string | null
  reference: string | null
  status: GradeItem['status']
  score: number | null
  full_score: number | null
  error_cause: ErrorCause | null
  pitfalls: string[]
  knowledge: string[]
  topics: TopicRef[]
  chapters: TopicRef[]
  diagnosis: string
  advice: string
  page: number | null
  corrected: boolean
  photos: boolean
  mastery_status: MasteryStatus
  source_kind: MistakeSourceKind
  exam_id: string | null
  days_open: number
  stubborn: boolean
  fail_count?: number
  question_id?: string | null
  stem_figures?: MistakeFigure[]
}

export interface SourceCounts {
  total_runs: number
  exam_runs: number
  work_runs: number
}

export interface LossSplit {
  recoverable_count: number
  capability_count: number
  unclassified_count: number
  recoverable_lost: number
  capability_lost: number
  scored_mistake_count: number
}

export interface PitfallStat {
  id: string | null
  name: string
  count: number
  recent_count: number
  sample_work_id: string | null
  sample_number: string | null
  sample_stem: string | null
  sample_date: string | null
}

export interface RecommendedCounts {
  choice: number
  fill_blank: number
  subjective: number
  proof: number
}

export interface TopicHealth {
  id: string | null
  taxonomy_version_id: string | null
  name: string
  chapter: TopicRef | null
  wrong: number
  total: number
  recent_wrong: number
  recent_total: number
  earlier_wrong: number
  earlier_total: number
  lost_points: number
  status: TopicHealthStatus
  priority_score: number
  recommended_difficulty?: 'estimated_easy' | 'estimated_medium' | 'estimated_hard'
  recommended_counts?: RecommendedCounts
}

export interface ExamSlotZone {
  zone: SlotZoneKey
  label: string
  tier: SlotTier
  exam_count: number
  item_count: number
  avg_score: number
  avg_full: number
  avg_lost: number
  score_rate: number
  recoverable_lost: number
  capability_lost: number
  stability: SlotStability
  latest_rate?: number | null
  prev_avg_rate?: number | null
  rate_delta?: number | null
}

export interface ExamSlotBreakdown {
  included_exams: number
  drill_runs?: number
  excluded_runs: number
  unmatched_items: number
  target_score: number | null
  avg_full_score: number | null
  recent_avg_score: number | null
  gap_score: number | null
  avg_recoverable_lost: number
  avg_base_mid_lost: number
  zones: ExamSlotZone[]
}

export interface SprintInsights {
  range: SummaryRange
  sources: SourceCounts
  judged: number
  correct: number
  partial: number
  incorrect: number
  blank: number
  loss_split: LossSplit
  causes: Partial<Record<ErrorCause | 'unclassified', number>>
  pitfalls: PitfallStat[]
  topics: TopicHealth[]
  exam_slots: ExamSlotBreakdown
  sprint_note: string | null
  sprint_note_shared?: boolean
  mistake_totals?: Record<string, number>
  exam_matrix?: ExamMatrix | null
  effective_strengths?: EffectiveStrength[]
  archive_index?: ArchiveIndexRow[]
  review_plan?: ReviewPlanRow[]
}

export type BandKey = 'fill_1_8' | 'fill_9_12' | 'choice_13_16' | 'subj_17_19' | 'subj_20' | 'subj_21'
export type BandHighlight = 'progress' | 'cliff' | 'normal'

export interface ExamMatrixRow {
  run_id: string
  exam_id: string | null
  name: string
  exam_date: string
  date_estimated: boolean
  fill_score: number
  choice_score: number
  objective_score: number
  subjective_score: number
  total_score: number
  total_full: number
  page_count: number
  has_photos: boolean
  page_roles?: string[] | null
}

export interface ReferenceExamRow {
  run_id: string
  name: string
  exam_date: string
  completeness: string
  judged_count: number
  estimated_score: number | null
  page_count: number
  has_photos: boolean
  page_roles?: string[] | null
}

export interface BandCell {
  run_id: string
  exam_name: string
  score: number
  full: number
  rate: number
}

export interface BandMatrixRow {
  band: BandKey
  label: string
  standard_full: number
  per_exam: BandCell[]
  total_score: number
  total_full: number
  aggregate_rate: number
  highlight: BandHighlight
}

export interface ExamDeltaSummary {
  first_name: string
  latest_name: string
  total_delta: number
  objective_delta: number
  subjective_delta: number
}

export interface ExamMatrix {
  complete_exams: ExamMatrixRow[]
  reference_exams: ReferenceExamRow[]
  band_matrix: BandMatrixRow[]
  delta_summary: ExamDeltaSummary | null
}

export interface EvidenceRef {
  run_id: string
  title: string
  date: string
  page: number | null
  has_photos: boolean
}

export interface EffectiveStrength {
  id: string | null
  name: string
  chapter: TopicRef | null
  status: 'improving' | 'stable'
  evidence: EvidenceRef[]
}

export interface ArchiveIndexRow {
  run_id: string
  date: string
  title: string
  kind_label: string
  completeness: string
  date_estimated: boolean
  page_count: number
  has_photos: boolean
  page_roles?: string[] | null
  status?: string
  published?: boolean
}

export interface ReviewPlanRow {
  period: string
  tasks: string
  target: string
}

export type HandoutBand = 'fill_1_8' | 'fill_9_12' | 'choice_13_16' | 'subj_17_19' | 'subj_20_early' | 'subj_21_early'

export interface HandoutPlanRequest {
  title: string
  days: number
  target_bands: HandoutBand[]
  knowledge_ids?: string[]
  truncate_final_subquestion: boolean
  exclude_done: boolean
  region_filter: string | null
}

export interface HandoutQuestionItem {
  question_id: string
  band: HandoutBand
  band_label: string
  question_type: string
  source_paper: string
  region: string | null
  exam_year: number | null
  question_no: string | null
  stem_student: string
  truncated_third_part: boolean
  answer_text: string | null
  solution_text: string | null
  stem_figures: MistakeFigure[]
}

export interface HandoutDayPlan {
  day: number
  label: string
  is_checkpoint: boolean
  minutes: number
  items: HandoutQuestionItem[]
}

export interface HandoutPlanResponse {
  title: string
  student_name: string
  days: number
  total_questions: number
  excluded_done_count: number
  region_fallback: boolean
  shortfall_notes: string[]
  schedule: HandoutDayPlan[]
}

export interface RedoMatchItem {
  work_id: string
  index: number
  original_number: string
  redo_number: string
  redo_status: GradeItem['status']
  current_mastery: MasteryStatus
  fail_count: number
}

export interface RedoReviewSuggestions {
  task_id: string | null
  task_title: string | null
  suggested_mastered: RedoMatchItem[]
  repeated_failed: RedoMatchItem[]
}

export interface RedoTarget {
  work_id: string
  index: number
}

/** 高三冲刺全口径洞察：融合已发布学生作业与已确认正式考试。 */
export async function getSprintInsights(studentId: string, range: SummaryRange, signal?: AbortSignal) {
  return (await api.get<SprintInsights>(`/learning/students/${encodeURIComponent(studentId)}/sprint-insights`, {
    params: { range }, signal,
  })).data
}

/** 教师端全口径错题本。 */
export async function listStudentMistakes(studentId: string, signal?: AbortSignal) {
  return (await api.get<MistakeItem[]>(`/learning/students/${encodeURIComponent(studentId)}/mistakes`, { signal })).data
}

/** 更新错题三态消错状态：待重做 / 已订正待复验 / 已攻克。 */
export async function setMistakeMasteryStatus(
  studentId: string, workId: string, index: number, status: MasteryStatus,
) {
  await api.put(
    `/learning/students/${encodeURIComponent(studentId)}/mistakes/${encodeURIComponent(workId)}/${index}`,
    { status },
  )
}

/** 保存老师为该生定稿的考前时间与题位取舍备忘及学生端同步开关。 */
export async function saveSprintNote(
  studentId: string,
  sprintNote: string | null,
  sprintNoteShared?: boolean,
) {
  return (await api.patch<{ sprint_note: string | null, sprint_note_shared: boolean }>(
    `/learning/students/${encodeURIComponent(studentId)}/sprint-note`,
    {
      sprint_note: sprintNote,
      ...(sprintNoteShared !== undefined ? { sprint_note_shared: sprintNoteShared } : {}),
    },
  )).data
}

/** 当批改记录关联重做巩固卷任务时，获取原错题销账/二刷仍错建议。 */
export async function getRedoSuggestions(studentId: string, runId: string, signal?: AbortSignal) {
  return (await api.get<RedoReviewSuggestions>(
    `${record(studentId, runId)}/redo-suggestions`,
    { signal },
  )).data
}

/** 老师一键确认重做卷复验结果：答对题销账为已攻克，二刷仍错题累加失败次数。 */
export async function applyRedoReview(
  studentId: string, runId: string, body: { mastered: RedoTarget[], failed: RedoTarget[] },
) {
  await api.post(`${record(studentId, runId)}/apply-redo-review`, body)
}

/** 教师端微信多图批量归档，支持标注试题/答题卡/补充页并永久留存原图。 */
export async function createArchiveGrading(
  studentId: string,
  payload: {
    files: File[]
    pageRoles: PageRole[]
    kind: 'homework' | 'test'
    workDate: string
    title?: string
    completeness: Completeness
    dateEstimated: boolean
  },
) {
  const form = new FormData()
  form.append('kind', payload.kind)
  form.append('work_date', payload.workDate)
  if (payload.title?.trim()) form.append('title', payload.title.trim())
  form.append('completeness', payload.completeness)
  form.append('date_estimated', String(payload.dateEstimated))
  form.append('page_roles_json', JSON.stringify(payload.pageRoles))
  for (const file of payload.files) form.append('files', file)
  return (await api.post<GradingRun>(`${collection(studentId)}/archive`, form, {
    timeout: 120_000,
  })).data
}

/** 往同一场次事后补传照片（例如先存试题，出分后再补答题卡）。 */
export async function appendArchivePages(
  studentId: string,
  runId: string,
  version: number,
  files: File[],
  pageRoles: PageRole[],
) {
  const form = new FormData()
  form.append('version', String(version))
  form.append('page_roles_json', JSON.stringify(pageRoles))
  for (const file of files) form.append('files', file)
  return (await api.post<GradingRun>(`${record(studentId, runId)}/pages`, form, {
    timeout: 120_000,
  })).data
}

/** 更新归档元数据：卷名、卷面日期、日期推定、完整度或页面角色。 */
export async function updateGradingMeta(
  studentId: string,
  runId: string,
  body: {
    version: number
    work_title?: string | null
    work_date?: string | null
    completeness?: Completeness | null
    date_estimated?: boolean | null
    page_roles?: PageRole[] | null
  },
) {
  return (await api.patch<GradingRun>(`${record(studentId, runId)}/meta`, body)).data
}

/** 保存该生的两周复测过关标准表。 */
export async function saveReviewPlan(studentId: string, items: ReviewPlanRow[]) {
  return (await api.patch<ReviewPlanRow[]>(
    `/learning/students/${encodeURIComponent(studentId)}/review-plan`,
    { items },
  )).data
}

/** 按上海高三题位从正式题库编排多日专项提分讲义。 */
export async function generateHandoutPlan(studentId: string, body: HandoutPlanRequest) {
  return (await api.post<HandoutPlanResponse>(
    `/learning/students/${encodeURIComponent(studentId)}/handout-plan`,
    body,
    { timeout: 60_000 },
  )).data
}
