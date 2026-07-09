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

export type ZjwSourceQuestionDetail = {
  source_question_id: string
  paper: {
    paper_id: string
    title?: string | null
    url?: string | null
    file_id?: string | null
    split_run_id?: string | null
    render_id?: string | null
  }
  metadata: {
    source_version: number
    is_current: boolean
    question_no?: string | null
    question_type_source?: string | null
    question_type_norm?: string | null
    difficulty_coefficient?: number | null
    difficulty_hint?: string | null
    knowledge_points?: string[] | null
    quality_flags?: string[] | null
    status?: string | null
    error_code?: string | null
    error_message?: string | null
  }
  preview: {
    preview_png_url?: string | null
    preview_html_available?: boolean
  }
  task?: {
    file_id?: string | null
    processing_task_id?: string | null
    task_status?: string | null
    current_stage?: string | null
    target_step?: string | null
    paper_status?: string | null
    error_code?: string | null
    error_message?: string | null
  } | null
  split?: {
    split_run_id?: string | null
    status?: string | null
    document_type?: string | null
    split_strategy?: string | null
    rule_version?: string | null
    low_confidence_count?: number | null
    question_count_expected?: number | null
    question_count_matched?: number | null
    error_code?: string | null
    error_message?: string | null
  } | null
  split_evidence?: {
    strategy?: string | null
    rule_version?: string | null
    markdown_span?: Record<string, unknown> | null
    page_range?: number[] | null
    block_ids?: string[] | null
    confidence?: number | null
    warnings?: string[] | null
  } | null
  links: {
    draft_id?: string | null
    question_id?: string | null
  }
}

export type ZjwPaperSummary = {
  paper_id: string
  title?: string | null
  url: string
  status: string
  document_type: string
  split_strategy: string
  source_version?: number | null
  question_count: number
  draft_count: number
  file_id?: string | null
  task_id?: string | null
  render_id?: string | null
  split_run_id?: string | null
  error_code?: string | null
  error_message?: string | null
  updated_at?: string | null
}

export type ZjwFailedQuestionInfo = {
  source_question_id: string
  source_order?: number | null
  question_no?: string | null
  error_code?: string | null
  error_message?: string | null
  source_url?: string | null
}

export type ZjwPaperDetailResponse = {
  paper: ZjwPaperSummary
  url_inputs: Array<Record<string, unknown>>
  renders: Array<Record<string, unknown>>
  split_runs: Array<Record<string, unknown>>
  questions: Array<Record<string, unknown>>
  failed_questions: ZjwFailedQuestionInfo[]
}

export type ZjwRetryResponse = {
  ok: boolean
  retry_from: string
  paper_id?: string | null
  source_question_id?: string | null
  task_id?: string | null
  polling_url?: string | null
  message: string
}

export type ZjwPaperRetryFrom = 'collect' | 'render' | 'mineru' | 'split'

export type ZjwQuestionRetryFrom = 'split_match' | 'draft' | 'classify'

export type ZjwPaperRetryRequest = {
  retry_from: ZjwPaperRetryFrom
  document_type?: 'pure_paper' | 'handout' | string
  split_strategy?: 'rule' | 'llm' | 'hybrid' | string
}

export type ZjwQuestionRetryRequest = {
  retry_from: ZjwQuestionRetryFrom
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

export type PublishToQuestionRequest = {
  question_id: string
  version: number
  mode?: 'strict' | 'normal' | 'quick'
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

export type QuestionZjwSourceHistoryItem = {
  link_id: string
  source_question_id: string
  source_version: number
  source_order: number
  draft_id?: string | null
  split_run_id: string
  render_id?: string | null
  file_id: string
  processing_task_id?: string | null
  status: string
  is_current_source: boolean
  created_at: string
  updated_at: string
  paper: {
    paper_id: string
    title?: string | null
    url?: string | null
  }
  question_no?: string | null
  question_type_source?: string | null
  question_type_norm?: string | null
  difficulty_hint?: string | null
  quality_flags?: unknown[] | null
  source_question_status: string
  preview_png_url?: string | null
}

export type QuestionZjwSourceHistoryResponse = {
  question_id: string
  version: number
  source_draft_id?: string | null
  items: QuestionZjwSourceHistoryItem[]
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
