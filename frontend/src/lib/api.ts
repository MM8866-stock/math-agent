import axios from 'axios'

export const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL || 'http://127.0.0.1:8000/api/v1'

export const api = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000,
})

export type PaginatedResponse<T> = {
  total: number
  page: number
  page_size: number
  items: T[]
}

export type UploadMetadata = {
  subject?: string
  stage?: string
  grade?: string
  source_name?: string
  source_year?: number
  source_region?: string
  license_type?: string
  batch_id?: string
  batch_name?: string
}

export type UploadResponse = {
  file_id: string
  task_id: string
  parse_status: string
  polling_url: string
  batch_id?: string | null
  batch_name?: string | null
}

export type FileInfo = {
  file_id: string
  batch_id?: string | null
  batch_name?: string | null
  filename: string
  file_type: string
  subject?: string | null
  stage?: string | null
  grade?: string | null
  total_pages?: number | null
  parse_status: string
  draft_count: number
  low_confidence_count: number
  quality_warnings?: string[]
  error?: { code?: string | null; message?: string | null } | null
  latest_task?: {
    task_id: string
    status: string
    current_step?: 'mineru' | 'split' | 'classify' | null
    steps: Array<{ step: string; status: string; progress?: number | null; error?: string | null }>
    started_at?: string | null
    finished_at?: string | null
  } | null
  created_at: string
  updated_at: string
}

export type FilePatchRequest = Partial<{
  subject: string
  stage: string
  grade: string
  parse_status: string
  source_name: string
  source_year: number
  source_region: string
  license_type: string
  error_code: string
  error_message: string
}>

export type FileSearchParams = {
  q?: string
  status?: string
  subject?: string
  batch_id?: string
  page?: number
  page_size?: number
}

export type PageInfo = {
  page_no: number
  page_image_url?: string | null
  markdown_url?: string | null
  json_url?: string | null
}

export type FilePagesResponse = {
  file_id: string
  total_pages: number
  pages: PageInfo[]
}

export type FileRetryRequest = {
  target_step?: 'mineru' | 'split' | 'classify' | string
  retry_from?: 'mineru' | 'split' | 'classify' | 'parsing' | 'normalizing' | 'splitting' | 'llm_correcting' | string
  page_range?: number[]
}

export type RetryResponse = {
  task_id: string
  parse_status: string
  polling_url: string
}

export type ImportBatchSummary = {
  batch_id: string
  name: string
  description?: string | null
  total_count: number
  uploaded_count: number
  running_count: number
  failed_count: number
  paused_count: number
  canceled_count: number
  review_pending_count: number
  published_count: number
  archived_count: number
  created_at: string
  updated_at: string
}

export type FileBulkActionRequest = {
  file_ids?: string[]
  batch_id?: string
  retry_from?: string
  target_step?: string
}

export type FileBulkActionResponse = {
  total: number
  success_count: number
  failed_count: number
  items: Array<{ file_id: string; ok: boolean; task_id?: string | null; message?: string | null }>
}

export type TaskStatus = {
  task_id: string
  stage?: string | null
  current_step?: 'mineru' | 'split' | 'classify' | null
  target_step?: 'mineru' | 'split' | 'classify' | null
  steps?: Array<{ step: string; status: string; progress?: number | null; error?: string | null }>
  progress?: number | null
  current_item?: number | null
  total_items?: number | null
  item_label?: string | null
  detail_message?: string | null
  status: 'pending' | 'running' | 'succeeded' | 'failed' | string
  message?: string | null
}

export type TopicItem = {
  id: string
  subject: string
  chapter: string
  name: string
  sort_order: number
}

export type TopicListResponse = {
  chapters: Array<{ chapter: string; topics: TopicItem[] }>
}

export type KnowledgePoint = {
  topic_id: string
  name: string
  chapter?: string
  role?: string
  confidence?: number | null
}

export type DraftSummary = {
  draft_id: string
  file_id: string
  question_no?: number | null
  stem_text?: string | null
  question_type: string
  confidence?: number | null
  binding_status?: string | null
  need_llm_correction?: boolean | null
  llm_status?: string | null
  review_status: string
  primary_topic_id?: string | null
  knowledge_points?: KnowledgePoint[] | null
  difficulty?: number | null
  difficulty_score?: number | null
  difficulty_label?: string | null
  classification_status?: string
  classification_confidence?: number | null
  content_status?: string
  metadata_status?: string
  version: number
  created_at: string
  updated_at: string
}

export type DraftDetail = DraftSummary & {
  raw_markdown?: string | null
  options_json?: Record<string, string> | null
  answer_text?: string | null
  solution_text?: string | null
  source_pages?: Array<Record<string, unknown>> | null
  source_bbox?: Record<string, unknown> | null
  figures?: string[] | null
  formulas?: unknown[] | null
  binding_score?: number | null
  binding_detail?: Record<string, unknown> | null
  llm_suggestions?: Record<string, string> | null
  human_edited_fields?: string[] | null
  review_comment?: string | null
  difficulty_meta?: Record<string, unknown> | null
  difficulty_rubric_id?: string | null
  classification_error?: string | null
}

export type DraftSourceBlock = {
  block_id: string
  source_block_id?: string | null
  page_no: number
  reading_order?: number | null
  block_type: string
  text?: string | null
  markdown_text?: string | null
  bbox?: Record<string, unknown> | null
  asset_url?: string | null
  linked: boolean
}

export type DraftSourcePage = {
  page_no: number
  bbox?: Record<string, unknown> | null
  page_image_url?: string | null
  blocks: DraftSourceBlock[]
}

export type DraftSource = {
  draft_id: string
  file_id: string
  filename: string
  source_pages: Array<Record<string, unknown>>
  source_bbox?: Record<string, unknown> | null
  source_block_ids: string[]
  pages: DraftSourcePage[]
}

export type DraftPatchRequest = Partial<Pick<DraftDetail, 'stem_text' | 'options_json' | 'answer_text' | 'solution_text' | 'question_type' | 'review_comment' | 'primary_topic_id' | 'knowledge_points' | 'difficulty' | 'difficulty_score' | 'difficulty_label' | 'difficulty_meta' | 'difficulty_rubric_id' | 'classification_status' | 'classification_confidence'>> & {
  version: number
  content_status?: string
  metadata_status?: string
}

export type DraftPatchResponse = {
  draft_id: string
  version: number
  review_status: string
  updated_at: string
}

export type DraftSplitRequest = {
  split_after_block_id?: string
  split_after_line?: number
}

export type DraftSplitResponse = {
  original_draft_id: string
  original_status: string
  new_drafts: Array<{ draft_id: string; question_no?: number | null; review_status: string; version: number }>
}

export type DraftMergeRequest = {
  target_draft_id: string
}

export type DraftMergeResponse = {
  merged_draft_id: string
  source_status: string
  target_status: string
  new_draft: { draft_id: string; question_no?: number | null; review_status: string; version: number }
}

export type LlmCorrectResponse = {
  task_id: string
  llm_status: string
  polling_url: string
}

export type DraftClassifyResponse = {
  draft_id: string
  classification_status: string
  metadata_status?: string
  primary_topic_id?: string | null
  knowledge_points?: KnowledgePoint[] | null
  difficulty?: number | null
  difficulty_score?: number | null
  difficulty_label?: string | null
  difficulty_meta?: Record<string, unknown> | null
  classification_error?: string | null
}

export type PublishRequest = {
  subject: string
  stage?: string
  grade?: string
  mode?: 'strict' | 'normal' | 'quick'
}

export type PublishResponse = {
  question_id: string
  draft_id: string
  quality_status: string
  warnings?: string[]
}

export type BatchPublishResponse = {
  data: {
    succeeded: Array<{ draft_id: string; question_id: string; warnings?: string[] }>
    failed: Array<{ draft_id: string; error_code?: string; message?: string }>
  }
  summary: {
    total: number
    success_count: number
    failed_count: number
  }
}

export type QuestionSummary = {
  question_id: string
  question_type: string
  stem_text: string
  stem_highlight?: string | null
  answer_text?: string | null
  options_json?: Record<string, string> | null
  source_file_id?: string | null
  subject: string
  stage?: string | null
  grade?: string | null
  license_type?: string | null
  primary_topic_id?: string | null
  knowledge_points?: KnowledgePoint[] | null
  difficulty?: number | null
  difficulty_score?: number | null
  difficulty_label?: string | null
  metadata_status?: string | null
  content_status?: string | null
  version: number
  created_at: string
}

export type QuestionDetail = QuestionSummary & {
  solution_text?: string | null
  source_draft_id?: string | null
  source_pages?: Array<Record<string, unknown>> | null
  source_bbox?: Record<string, unknown> | null
  figures?: string[] | null
  formulas?: unknown[] | null
  quality_status: string
  created_by?: string | null
  approved_by?: string | null
  approved_at?: string | null
  updated_at: string
  difficulty_meta?: Record<string, unknown> | null
  difficulty_rubric_id?: string | null
  classification_status?: string | null
  classification_confidence?: number | null
}

export type QuestionSearchParams = {
  q?: string
  subject?: string
  stage?: string
  grade?: string
  question_type?: string
  topic_id?: string
  difficulty?: number
  min_difficulty_score?: number
  max_difficulty_score?: number
  metadata_status?: string
  content_status?: string
  has_answer?: boolean
  source_year?: number
  source_region?: string
  license_type?: string
  created_after?: string
  created_before?: string
  sort?: string
  page?: number
  page_size?: number
}

function definedParams(params?: Record<string, unknown>) {
  // 查询参数只传有业务含义的值，避免空字符串把后端筛选成“匹配空值”。
  return Object.fromEntries(
    Object.entries(params || {}).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  )
}

export async function uploadFile(file: File, metadata: UploadMetadata = {}) {
  // 上传接口同时创建文件记录和解析任务，metadata 会成为后续草稿/题目的来源信息。
  const form = new FormData()
  form.append('file', file)
  Object.entries(metadata).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') form.append(key, String(value))
  })
  const { data } = await api.post<UploadResponse>('/files/upload', form)
  return data
}

export async function getFileInfo(fileId: string) {
  const { data } = await api.get<FileInfo>(`/files/${fileId}`)
  return data
}

export async function listFiles(params: FileSearchParams = {}) {
  // 文件库和导入阶段页共用这个列表接口，通过 status/batch_id 区分不同业务视图。
  const { data } = await api.get<PaginatedResponse<FileInfo>>('/files', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

export async function listImportBatches() {
  const { data } = await api.get<ImportBatchSummary[]>('/files/batches')
  return data
}

export async function getImportBatchFiles(batchId: string, params: { page?: number; page_size?: number } = {}) {
  const { data } = await api.get<PaginatedResponse<FileInfo>>(`/files/batches/${batchId}`, {
    params: definedParams({ page: 1, page_size: 100, ...params }),
  })
  return data
}

export async function updateFile(fileId: string, body: FilePatchRequest) {
  const { data } = await api.patch<FileInfo>(`/files/${fileId}`, body)
  return data
}

export async function getFilePages(fileId: string, pageNo?: number) {
  const { data } = await api.get<FilePagesResponse>(`/files/${fileId}/pages`, {
    params: definedParams({ page_no: pageNo }),
  })
  return data
}

export async function retryFile(fileId: string, body: FileRetryRequest = {}) {
  // 单文件重试可以从 mineru/split/classify 任一阶段回放，后端负责清理对应产物。
  const { data } = await api.post<RetryResponse>(`/files/${fileId}/retry`, body)
  return data
}

export async function retryFilesBulk(body: FileBulkActionRequest) {
  // 批量动作允许按 file_ids 或 batch_id 执行，前端导入页用它做整批重试。
  const { data } = await api.post<FileBulkActionResponse>('/files/bulk/retry', body)
  return data
}

export async function pauseFilesBulk(body: FileBulkActionRequest) {
  const { data } = await api.post<FileBulkActionResponse>('/files/bulk/pause', body)
  return data
}

export async function cancelFilesBulk(body: FileBulkActionRequest) {
  const { data } = await api.post<FileBulkActionResponse>('/files/bulk/cancel', body)
  return data
}

export async function cancelFile(fileId: string) {
  await api.delete(`/files/${fileId}`)
}

export async function clearAllFiles() {
  await api.post('/files/clear-all')
}

export async function pauseFileStage(fileId: string) {
  const { data } = await api.post<FileInfo>(`/files/${fileId}/pause`)
  return data
}

export async function archiveFile(fileId: string) {
  await api.post(`/files/${fileId}/archive`)
}

export async function getTaskStatus(taskId: string) {
  // 任务轮询返回三阶段 steps 和细粒度 item 进度，是导入页进度条的数据源。
  const { data } = await api.get<TaskStatus>(`/tasks/${taskId}`)
  return data
}

export type MetadataSuggestion = {
  suggestion_id: string
  draft_id?: string | null
  question_id?: string | null
  source: string
  model?: string | null
  prompt_version?: string | null
  primary_topic_id?: string | null
  knowledge_points?: KnowledgePoint[] | null
  difficulty?: number | null
  difficulty_score?: number | null
  difficulty_label?: string | null
  difficulty_meta?: Record<string, unknown> | null
  difficulty_rubric_id?: string | null
  confidence?: number | null
  evidence?: Record<string, unknown> | null
  raw_output?: Record<string, unknown> | null
  error_message?: string | null
  status: string
  created_at: string
}

export type MetadataStatusResponse = {
  draft_id: string
  metadata_status: string
  classification_status: string
  version: number
}

export type BatchDraftStatusResponse = {
  data: {
    succeeded: Array<{ draft_id: string }>
    failed: Array<{ draft_id: string; message?: string }>
  }
  summary: {
    total: number
    success_count: number
    failed_count: number
  }
}

export type IngestionIssue = {
  issue_id: string
  file_id: string
  draft_id?: string | null
  stage: string
  issue_type: string
  severity: string
  message: string
  details?: Record<string, unknown> | null
  status: string
  created_at: string
}

export async function listTopics(subject = 'math') {
  // 知识点列表按章节分组，审核页、题库筛选和分类确认共用。
  const { data } = await api.get<TopicListResponse>('/topics', {
    params: definedParams({ subject }),
  })
  return data
}

export async function listDrafts(fileId: string, params: { page?: number; page_size?: number; content_status?: string; metadata_status?: string } = {}) {
  const { data } = await api.get<PaginatedResponse<DraftSummary>>('/question-drafts', {
    params: definedParams({ file_id: fileId, ...params }),
  })
  return data
}

export async function getDraftDetail(draftId: string) {
  const { data } = await api.get<DraftDetail>(`/question-drafts/${draftId}`)
  return data
}

export async function getDraftSource(draftId: string) {
  const { data } = await api.get<DraftSource>(`/question-drafts/${draftId}/source`)
  return data
}

export async function patchDraft(draftId: string, body: DraftPatchRequest) {
  // 草稿修改必须带 version，由后端乐观锁防止多人审核时互相覆盖。
  const { data } = await api.patch<DraftPatchResponse>(`/question-drafts/${draftId}`, body)
  return data
}

export async function llmCorrectDraft(draftId: string) {
  // 单题 LLM 纠错是建议模式，人工已编辑字段不会被后端自动覆盖。
  const { data } = await api.post<LlmCorrectResponse>(`/question-drafts/${draftId}/llm-correct`)
  return data
}

export async function classifyDraft(draftId: string) {
  const { data } = await api.post<DraftClassifyResponse>(`/question-drafts/${draftId}/classify`)
  return data
}

export async function listMetadataSuggestions(draftId: string) {
  const { data } = await api.get<MetadataSuggestion[]>(`/question-drafts/${draftId}/metadata-suggestions`)
  return data
}

export async function listIngestionIssues(draftId: string) {
  const { data } = await api.get<IngestionIssue[]>(`/question-drafts/${draftId}/ingestion-issues`)
  return data
}

export async function confirmDraftMetadata(draftId: string) {
  // 元数据确认把自动建议转成人工认可状态，发布时严格模式会依赖这个状态。
  const { data } = await api.post<MetadataStatusResponse>(`/question-drafts/${draftId}/metadata/confirm`)
  return data
}

export async function skipDraftMetadata(draftId: string) {
  const { data } = await api.post<MetadataStatusResponse>(`/question-drafts/${draftId}/metadata/skip`)
  return data
}

export async function acceptMetadataSuggestion(draftId: string, suggestionId: string) {
  const { data } = await api.post<MetadataStatusResponse>(`/question-drafts/${draftId}/metadata-suggestions/${suggestionId}/accept`)
  return data
}

export async function rejectMetadataSuggestion(draftId: string, suggestionId: string) {
  const { data } = await api.post<MetadataStatusResponse>(`/question-drafts/${draftId}/metadata-suggestions/${suggestionId}/reject`)
  return data
}

export async function batchSkipMetadata(draftIds: string[]) {
  const { data } = await api.post<BatchDraftStatusResponse>('/question-drafts/batch-metadata/skip', {
    draft_ids: draftIds,
  })
  return data
}

export async function batchMarkContentReady(draftIds: string[]) {
  const { data } = await api.post<BatchDraftStatusResponse>('/question-drafts/batch-content/ready', {
    draft_ids: draftIds,
  })
  return data
}

export async function splitDraft(draftId: string, body: DraftSplitRequest) {
  // 拆题/合题保留草稿 lineage，用户修正切题边界后再进入发布流程。
  const { data } = await api.post<DraftSplitResponse>(`/question-drafts/${draftId}/split`, body)
  return data
}

export async function mergeDraft(draftId: string, body: DraftMergeRequest) {
  const { data } = await api.post<DraftMergeResponse>(`/question-drafts/${draftId}/merge`, body)
  return data
}

export async function publishDraft(draftId: string, body: PublishRequest) {
  // 发布会把已审核草稿固化成正式题目，并按 mode 执行不同严格程度的质量校验。
  const { data } = await api.post<PublishResponse>(`/question-drafts/${draftId}/publish`, body)
  return data
}

export async function batchPublishDrafts(draftIds: string[], body: PublishRequest) {
  const { data } = await api.post<BatchPublishResponse>('/question-drafts/batch-publish', {
    draft_ids: draftIds,
    ...body,
  })
  return data
}

export async function deleteDraft(draftId: string) {
  await api.delete(`/question-drafts/${draftId}`)
}

export async function searchQuestions(params: QuestionSearchParams = {}) {
  // 题库搜索组合关键词、知识点、难度、来源和质量状态，是正式题目的主入口。
  const { data } = await api.get<PaginatedResponse<QuestionSummary>>('/questions/search', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

export async function getQuestionDetail(questionId: string) {
  const { data } = await api.get<QuestionDetail>(`/questions/${questionId}`)
  return data
}
