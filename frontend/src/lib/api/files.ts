import { api, definedParams } from './client'
import type { FileBulkActionRequest, FileBulkActionResponse, FileInfo, FilePatchRequest, FilePagesResponse, FileRetryRequest, FileSearchParams, ImportBatchSummary, PaginatedResponse, RetryResponse, UploadMetadata, UploadResponse } from './types'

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
