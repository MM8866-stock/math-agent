import type { ApiErrorDetail } from '@/lib/api/types'


export interface ErrorView {
  message: string
  requestId?: string
  conflict: boolean
  forbidden: boolean
}

const messages: Record<string, string> = {
  VERSION_CONFLICT: '数据已被其他操作更新，请刷新后重试。',
  RESOURCE_NOT_FOUND: '请求的数据不存在或已被删除。',
  RESOURCE_IN_USE: '该数据仍被其他内容引用，暂时不能删除。',
  RESULT_IS_CURRENT: '当前生效的处理结果不能删除。',
  PERMISSION_DENIED: '当前账号没有执行此操作的权限。',
  ACCESS_DENIED: '当前账号没有执行此操作的权限。',
  INVALID_TOKEN: '登录状态已失效，请重新登录。',
  FILE_TOO_LARGE: '文件大小超过限制，请选择更小的 PDF。',
  UNSUPPORTED_FORMAT: '仅支持 PDF 文件。',
  MIME_MISMATCH: '文件扩展名与实际内容不一致。',
  INVALID_FILE: '文件内容无效，请重新选择 PDF。',
  RATE_LIMITED: '请求过于频繁，请稍后重试。',
  BINDING_FAILED: '模型连接测试失败，请检查服务地址和配置。',
  MODEL_NOT_CONFIGURED: '尚未配置题目向量模型，请先在模型设置中完成配置。',
  UPSTREAM_ERROR: '模型服务暂时不可用，请稍后重试。',
  UPSTREAM_TIMEOUT: '模型服务响应超时，请稍后重试。',
  EMBEDDING_NAMESPACE_QUARANTINED: '当前题目向量正在修复，检索和新导入暂不可用，请稍后重试。',
}

export function toErrorView(error: unknown): ErrorView {
  const detail = extractApiError(error)
  const code = detail?.code
  return {
    message: (code && messages[code]) || '操作失败，请稍后重试。',
    requestId: detail?.request_id || undefined,
    conflict: code === 'VERSION_CONFLICT',
    forbidden: code === 'PERMISSION_DENIED' || code === 'ACCESS_DENIED',
  }
}

function extractApiError(error: unknown): ApiErrorDetail | undefined {
  if (!error || typeof error !== 'object') return undefined
  const response = (error as { response?: unknown }).response
  if (!response || typeof response !== 'object') return undefined
  const data = (response as { data?: unknown }).data
  if (!data || typeof data !== 'object') return undefined
  const detail = (data as { error?: unknown }).error
  if (!detail || typeof detail !== 'object') return undefined
  const candidate = detail as Partial<ApiErrorDetail>
  if (typeof candidate.code !== 'string' || typeof candidate.message !== 'string') {
    return undefined
  }
  return candidate as ApiErrorDetail
}
