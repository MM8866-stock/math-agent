import { api, definedParams } from './client'
import type { BatchDraftStatusResponse, BatchPublishResponse, DraftClassifyResponse, DraftDetail, DraftMergeRequest, DraftMergeResponse, DraftPatchRequest, DraftPatchResponse, DraftSource, DraftSplitRequest, DraftSplitResponse, DraftSummary, IngestionIssue, LlmCorrectResponse, MetadataStatusResponse, MetadataSuggestion, PaginatedResponse, PublishRequest, PublishResponse, PublishToQuestionRequest } from './types'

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
 * 用草稿更新一个已有正式题。
 *
 * 参数:
 * draftId: 草稿编号。
 * body: 目标正式题、当前版本和发布校验模式。
 *
 * 返回:
 * 被更新的正式题编号、草稿编号和发布警告。
 */
export async function publishDraftToQuestion(draftId: string, body: PublishToQuestionRequest) {
  const { data } = await api.post<PublishResponse>(`/question-drafts/${draftId}/publish-to-question`, body)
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
