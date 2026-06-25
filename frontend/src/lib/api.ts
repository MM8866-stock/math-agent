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

/**
 * 过滤接口查询参数中的空值。
 *
 * 参数:
 * params: 待发送到后端的查询参数对象。
 *
 * 返回:
 * 只保留非空业务值的新对象。
 */
function definedParams(params?: Record<string, unknown>) {
  // 查询参数只传有业务含义的值，避免空字符串把后端筛选成“匹配空值”。
  return Object.fromEntries(
    Object.entries(params || {}).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  )
}

/**
 * 上传单个文件并创建解析任务。
 *
 * 参数:
 * file: 浏览器选择或拖拽得到的文件对象。
 * metadata: 学科、来源、授权和批次等上传元数据。
 *
 * 返回:
 * 后端返回的文件编号、任务编号、轮询地址和批次信息。
 */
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

/**
 * 查询单个文件的导入状态。
 *
 * 参数:
 * fileId: 文件编号。
 *
 * 返回:
 * 文件摘要、最新任务和质量提示。
 */
export async function getFileInfo(fileId: string) {
  const { data } = await api.get<FileInfo>(`/files/${fileId}`)
  return data
}

/**
 * 分页查询导入文件列表。
 *
 * 参数:
 * params: 文件名、状态、学科、批次和分页筛选条件。
 *
 * 返回:
 * 带分页信息的文件列表。
 */
export async function listFiles(params: FileSearchParams = {}) {
  // 文件库和导入阶段页共用这个列表接口，通过 status/batch_id 区分不同业务视图。
  const { data } = await api.get<PaginatedResponse<FileInfo>>('/files', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

/**
 * 查询导入批次汇总。
 *
 * 返回:
 * 最近导入批次及各状态数量。
 */
export async function listImportBatches() {
  const { data } = await api.get<ImportBatchSummary[]>('/files/batches')
  return data
}

/**
 * 查询某个导入批次下的文件。
 *
 * 参数:
 * batchId: 导入批次编号。
 * params: 分页参数。
 *
 * 返回:
 * 带分页信息的批次文件列表。
 */
export async function getImportBatchFiles(batchId: string, params: { page?: number; page_size?: number } = {}) {
  const { data } = await api.get<PaginatedResponse<FileInfo>>(`/files/batches/${batchId}`, {
    params: definedParams({ page: 1, page_size: 100, ...params }),
  })
  return data
}

/**
 * 人工更新文件元数据或解析状态。
 *
 * 参数:
 * fileId: 文件编号。
 * body: 要修正的文件字段。
 *
 * 返回:
 * 更新后的文件信息。
 */
export async function updateFile(fileId: string, body: FilePatchRequest) {
  const { data } = await api.patch<FileInfo>(`/files/${fileId}`, body)
  return data
}

/**
 * 查询文件解析页产物。
 *
 * 参数:
 * fileId: 文件编号。
 * pageNo: 可选页码。
 *
 * 返回:
 * 页面图片、Markdown 和 JSON 产物地址。
 */
export async function getFilePages(fileId: string, pageNo?: number) {
  const { data } = await api.get<FilePagesResponse>(`/files/${fileId}/pages`, {
    params: definedParams({ page_no: pageNo }),
  })
  return data
}

/**
 * 重试单个文件的导入流水线。
 *
 * 参数:
 * fileId: 文件编号。
 * body: 重试起点和目标阶段。
 *
 * 返回:
 * 新任务编号、文件状态和轮询地址。
 */
export async function retryFile(fileId: string, body: FileRetryRequest = {}) {
  // 单文件重试可以从 mineru/split/classify 任一阶段回放，后端负责清理对应产物。
  const { data } = await api.post<RetryResponse>(`/files/${fileId}/retry`, body)
  return data
}

/**
 * 批量重试文件或整个批次。
 *
 * 参数:
 * body: 文件编号列表或批次编号，以及重试阶段信息。
 *
 * 返回:
 * 每个文件的重试结果和汇总数量。
 */
export async function retryFilesBulk(body: FileBulkActionRequest) {
  // 批量动作允许按 file_ids 或 batch_id 执行，前端导入页用它做整批重试。
  const { data } = await api.post<FileBulkActionResponse>('/files/bulk/retry', body)
  return data
}

/**
 * 批量暂停正在运行的导入任务。
 *
 * 参数:
 * body: 文件编号列表或批次编号。
 *
 * 返回:
 * 每个文件的暂停结果和汇总数量。
 */
export async function pauseFilesBulk(body: FileBulkActionRequest) {
  const { data } = await api.post<FileBulkActionResponse>('/files/bulk/pause', body)
  return data
}

/**
 * 批量取消导入并清理临时产物。
 *
 * 参数:
 * body: 文件编号列表或批次编号。
 *
 * 返回:
 * 每个文件的取消结果和汇总数量。
 */
export async function cancelFilesBulk(body: FileBulkActionRequest) {
  const { data } = await api.post<FileBulkActionResponse>('/files/bulk/cancel', body)
  return data
}

/**
 * 取消单个文件导入。
 *
 * 参数:
 * fileId: 文件编号。
 */
export async function cancelFile(fileId: string) {
  await api.delete(`/files/${fileId}`)
}

/**
 * 取消所有未结束导入。
 *
 * 返回:
 * 后端无内容响应。
 */
export async function clearAllFiles() {
  await api.post('/files/clear-all')
}

/**
 * 暂停单个文件当前导入阶段。
 *
 * 参数:
 * fileId: 文件编号。
 *
 * 返回:
 * 暂停后的文件信息。
 */
export async function pauseFileStage(fileId: string) {
  const { data } = await api.post<FileInfo>(`/files/${fileId}/pause`)
  return data
}

/**
 * 归档单个文件。
 *
 * 参数:
 * fileId: 文件编号。
 */
export async function archiveFile(fileId: string) {
  await api.post(`/files/${fileId}/archive`)
}

/**
 * 查询异步任务进度。
 *
 * 参数:
 * taskId: 任务编号。
 *
 * 返回:
 * 总状态、当前阶段、三阶段进度和细粒度处理数量。
 */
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

/**
 * 查询知识点目录。
 *
 * 参数:
 * subject: 学科标识。
 *
 * 返回:
 * 按章节分组的知识点列表。
 */
export async function listTopics(subject = 'math') {
  // 知识点列表按章节分组，审核页、题库筛选和分类确认共用。
  const { data } = await api.get<TopicListResponse>('/topics', {
    params: definedParams({ subject }),
  })
  return data
}

/**
 * 查询某个文件下的题目草稿。
 *
 * 参数:
 * fileId: 文件编号。
 * params: 分页、内容状态和元数据状态筛选。
 *
 * 返回:
 * 带分页信息的草稿摘要列表。
 */
export async function listDrafts(fileId: string, params: { page?: number; page_size?: number; content_status?: string; metadata_status?: string } = {}) {
  const { data } = await api.get<PaginatedResponse<DraftSummary>>('/question-drafts', {
    params: definedParams({ file_id: fileId, ...params }),
  })
  return data
}

/**
 * 查询草稿详情。
 *
 * 参数:
 * draftId: 草稿编号。
 *
 * 返回:
 * 可供审核编辑的完整草稿数据。
 */
export async function getDraftDetail(draftId: string) {
  const { data } = await api.get<DraftDetail>(`/question-drafts/${draftId}`)
  return data
}

/**
 * 查询草稿原文溯源信息。
 *
 * 参数:
 * draftId: 草稿编号。
 *
 * 返回:
 * 来源文件、页图、OCR 块和绑定状态。
 */
export async function getDraftSource(draftId: string) {
  const { data } = await api.get<DraftSource>(`/question-drafts/${draftId}/source`)
  return data
}

/**
 * 更新草稿人工修订字段。
 *
 * 参数:
 * draftId: 草稿编号。
 * body: 带版本号的修订内容。
 *
 * 返回:
 * 更新后的版本号和审核状态。
 */
export async function patchDraft(draftId: string, body: DraftPatchRequest) {
  // 草稿修改必须带 version，由后端乐观锁防止多人审核时互相覆盖。
  const { data } = await api.patch<DraftPatchResponse>(`/question-drafts/${draftId}`, body)
  return data
}

/**
 * 触发单题大模型纠错。
 *
 * 参数:
 * draftId: 草稿编号。
 *
 * 返回:
 * 纠错任务编号、状态和轮询地址。
 */
export async function llmCorrectDraft(draftId: string) {
  // 单题 LLM 纠错是建议模式，人工已编辑字段不会被后端自动覆盖。
  const { data } = await api.post<LlmCorrectResponse>(`/question-drafts/${draftId}/llm-correct`)
  return data
}

/**
 * 手动重跑单个草稿的分类。
 *
 * 参数:
 * draftId: 草稿编号。
 *
 * 返回:
 * 最新知识点、难度和分类状态。
 */
export async function classifyDraft(draftId: string) {
  const { data } = await api.post<DraftClassifyResponse>(`/question-drafts/${draftId}/classify`)
  return data
}

/**
 * 查询草稿元数据建议历史。
 *
 * 参数:
 * draftId: 草稿编号。
 *
 * 返回:
 * 知识点和难度建议列表。
 */
export async function listMetadataSuggestions(draftId: string) {
  const { data } = await api.get<MetadataSuggestion[]>(`/question-drafts/${draftId}/metadata-suggestions`)
  return data
}

/**
 * 查询草稿导入质量问题。
 *
 * 参数:
 * draftId: 草稿编号。
 *
 * 返回:
 * 内容、绑定和解析阶段发现的问题列表。
 */
export async function listIngestionIssues(draftId: string) {
  const { data } = await api.get<IngestionIssue[]>(`/question-drafts/${draftId}/ingestion-issues`)
  return data
}

/**
 * 确认草稿当前元数据。
 *
 * 参数:
 * draftId: 草稿编号。
 *
 * 返回:
 * 更新后的元数据状态和版本号。
 */
export async function confirmDraftMetadata(draftId: string) {
  // 元数据确认把自动建议转成人工认可状态，发布时严格模式会依赖这个状态。
  const { data } = await api.post<MetadataStatusResponse>(`/question-drafts/${draftId}/metadata/confirm`)
  return data
}

/**
 * 跳过草稿元数据确认。
 *
 * 参数:
 * draftId: 草稿编号。
 *
 * 返回:
 * 更新后的元数据状态和版本号。
 */
export async function skipDraftMetadata(draftId: string) {
  const { data } = await api.post<MetadataStatusResponse>(`/question-drafts/${draftId}/metadata/skip`)
  return data
}

/**
 * 接受一条元数据建议。
 *
 * 参数:
 * draftId: 草稿编号。
 * suggestionId: 建议编号。
 *
 * 返回:
 * 更新后的元数据状态和版本号。
 */
export async function acceptMetadataSuggestion(draftId: string, suggestionId: string) {
  const { data } = await api.post<MetadataStatusResponse>(`/question-drafts/${draftId}/metadata-suggestions/${suggestionId}/accept`)
  return data
}

/**
 * 拒绝一条元数据建议。
 *
 * 参数:
 * draftId: 草稿编号。
 * suggestionId: 建议编号。
 *
 * 返回:
 * 更新后的元数据状态和版本号。
 */
export async function rejectMetadataSuggestion(draftId: string, suggestionId: string) {
  const { data } = await api.post<MetadataStatusResponse>(`/question-drafts/${draftId}/metadata-suggestions/${suggestionId}/reject`)
  return data
}

/**
 * 批量跳过草稿元数据确认。
 *
 * 参数:
 * draftIds: 草稿编号列表。
 *
 * 返回:
 * 每个草稿的处理结果和汇总数量。
 */
export async function batchSkipMetadata(draftIds: string[]) {
  const { data } = await api.post<BatchDraftStatusResponse>('/question-drafts/batch-metadata/skip', {
    draft_ids: draftIds,
  })
  return data
}

/**
 * 批量标记草稿内容可入库。
 *
 * 参数:
 * draftIds: 草稿编号列表。
 *
 * 返回:
 * 每个草稿的处理结果和汇总数量。
 */
export async function batchMarkContentReady(draftIds: string[]) {
  const { data } = await api.post<BatchDraftStatusResponse>('/question-drafts/batch-content/ready', {
    draft_ids: draftIds,
  })
  return data
}

/**
 * 按人工指定位置拆分草稿。
 *
 * 参数:
 * draftId: 原草稿编号。
 * body: 拆分位置请求。
 *
 * 返回:
 * 原草稿状态和新草稿列表。
 */
export async function splitDraft(draftId: string, body: DraftSplitRequest) {
  // 拆题/合题保留草稿 lineage，用户修正切题边界后再进入发布流程。
  const { data } = await api.post<DraftSplitResponse>(`/question-drafts/${draftId}/split`, body)
  return data
}

/**
 * 把一个草稿合并到目标草稿。
 *
 * 参数:
 * draftId: 源草稿编号。
 * body: 目标草稿编号请求。
 *
 * 返回:
 * 合并后的草稿状态和新草稿信息。
 */
export async function mergeDraft(draftId: string, body: DraftMergeRequest) {
  const { data } = await api.post<DraftMergeResponse>(`/question-drafts/${draftId}/merge`, body)
  return data
}

/**
 * 发布单个草稿到正式题库。
 *
 * 参数:
 * draftId: 草稿编号。
 * body: 学科、学段、年级和发布模式。
 *
 * 返回:
 * 正式题编号、草稿编号和发布警告。
 */
export async function publishDraft(draftId: string, body: PublishRequest) {
  // 发布会把已审核草稿固化成正式题目，并按 mode 执行不同严格程度的质量校验。
  const { data } = await api.post<PublishResponse>(`/question-drafts/${draftId}/publish`, body)
  return data
}

/**
 * 批量发布草稿到正式题库。
 *
 * 参数:
 * draftIds: 草稿编号列表。
 * body: 学科、学段、年级和发布模式。
 *
 * 返回:
 * 成功项、失败项和汇总数量。
 */
export async function batchPublishDrafts(draftIds: string[], body: PublishRequest) {
  const { data } = await api.post<BatchPublishResponse>('/question-drafts/batch-publish', {
    draft_ids: draftIds,
    ...body,
  })
  return data
}

/**
 * 软删除草稿。
 *
 * 参数:
 * draftId: 草稿编号。
 */
export async function deleteDraft(draftId: string) {
  await api.delete(`/question-drafts/${draftId}`)
}

/**
 * 搜索正式题库。
 *
 * 参数:
 * params: 关键词、知识点、难度、来源、质量状态和分页筛选。
 *
 * 返回:
 * 带分页信息的正式题摘要列表。
 */
export async function searchQuestions(params: QuestionSearchParams = {}) {
  // 题库搜索组合关键词、知识点、难度、来源和质量状态，是正式题目的主入口。
  const { data } = await api.get<PaginatedResponse<QuestionSummary>>('/questions/search', {
    params: definedParams({ page: 1, page_size: 20, ...params }),
  })
  return data
}

/**
 * 查询正式题详情。
 *
 * 参数:
 * questionId: 正式题编号。
 *
 * 返回:
 * 正式题完整内容、来源和元数据。
 */
export async function getQuestionDetail(questionId: string) {
  const { data } = await api.get<QuestionDetail>(`/questions/${questionId}`)
  return data
}
