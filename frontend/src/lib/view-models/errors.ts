import type { ApiErrorDetail } from '@/lib/api/types'


export interface ErrorView {
  message: string
  requestId?: string
  conflict: boolean
  forbidden: boolean
  /** 请求体校验失败（后端 422 或 VALIDATION_ERROR）。 */
  validation: boolean
  /** 字段名到可行动中文提示的映射；只含字段名，不回显字段值。 */
  fields: Record<string, string>
  /** 业务错误的结构化详情，供调用方按错误码解释失败原因。 */
  details?: unknown
}

const messages: Record<string, string> = {
  VALIDATION_ERROR: '提交的内容不符合要求，请按提示修正后重试。',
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
  EMBEDDING_NAMESPACE_QUARANTINED: '当前题目向量正在修复，检索和新导入暂不可用，请稍后重试。',
}

// 字段名统一用界面上的中文标签，管理员才知道该改哪一个输入框。
const FIELD_LABELS: Record<string, string> = {
  name: '显示名称',
  api_url: 'API 地址',
  api_key: 'API Key',
  model_name: '模型',
  provider_id: '服务商',
  provider_type: '服务商类型',
  enabled: '启用状态',
  version: '配置版本',
}

// 后端 pydantic 的英文 msg 是稳定口径，这里按关键片段翻成可执行的中文说明。
// 只根据字段名与规则生成文案，绝不回显字段值，避免把密钥写到界面上。
const VALIDATION_HINTS: { match: RegExp; text: string }[] = [
  {
    match: /absolute HTTPS URL/i,
    text: '必须是以 https:// 开头的完整地址，例如 https://api.example.com/v1。',
  },
  { match: /must not contain credentials/i, text: '不能包含用户名或密码。' },
  {
    match: /query string or fragment/i,
    text: '不能带查询参数或 # 锚点，请只填服务基地址。',
  },
  { match: /at least 8 characters/i, text: '至少需要 8 个字符。' },
  { match: /must not be empty/i, text: '不能为空。' },
  {
    match: /requires enabled=true/i,
    text: '填写模型时服务商必须保持启用状态。',
  },
  { match: /string_too_long|at most/i, text: '内容过长，请缩短后重试。' },
  { match: /field required|missing/i, text: '为必填项。' },
]

function fieldName(loc: unknown): string | null {
  if (!Array.isArray(loc)) return null
  // loc 形如 ["body", "api_url"]；取最后一个字符串段作为字段名。
  for (let index = loc.length - 1; index >= 0; index -= 1) {
    const part = loc[index]
    if (typeof part === 'string' && part !== 'body') return part
  }
  return null
}

function hintText(message: string): string {
  const hint = VALIDATION_HINTS.find((item) => item.match.test(message))
  return hint ? hint.text : '填写的内容不符合要求。'
}

function toFieldMessages(errors: unknown): Record<string, string> {
  if (!Array.isArray(errors)) return {}
  const fields: Record<string, string> = {}
  for (const entry of errors) {
    if (!entry || typeof entry !== 'object') continue
    const candidate = entry as { loc?: unknown; msg?: unknown; type?: unknown }
    const field = fieldName(candidate.loc)
    if (!field || field in fields) continue
    const rawMessage = [candidate.msg, candidate.type]
      .filter((value): value is string => typeof value === 'string')
      .join(' ')
    fields[field] = hintText(rawMessage)
  }
  return fields
}

function describeFields(fields: Record<string, string>): string {
  return Object.entries(fields)
    .map(([field, text]) => `${FIELD_LABELS[field] || field}${text}`)
    .join(' ')
}

export function toErrorView(error: unknown): ErrorView {
  const detail = extractApiError(error)
  if (detail) {
    const validation = detail.code === 'VALIDATION_ERROR'
    // BusinessError 的 details 可能就是 pydantic 错误数组；能解析就给字段级提示。
    const fields = validation ? toFieldMessages(detail.details) : {}
    const described = describeFields(fields)
    return {
      message: described || messages[detail.code] || '操作失败，请稍后重试。',
      requestId: detail.request_id || undefined,
      conflict: detail.code === 'VERSION_CONFLICT',
      forbidden: detail.code === 'PERMISSION_DENIED' || detail.code === 'ACCESS_DENIED',
      validation,
      fields,
      details: detail.details,
    }
  }
  // FastAPI 自带的 422 不走业务错误封装，响应体是裸的 detail 数组。
  const fields = toFieldMessages(extractValidationErrors(error))
  const described = describeFields(fields)
  if (described) {
    return {
      message: described,
      conflict: false,
      forbidden: false,
      validation: true,
      fields,
    }
  }
  return {
    message: '操作失败，请稍后重试。',
    conflict: false,
    forbidden: false,
    validation: false,
    fields: {},
  }
}

function responseData(error: unknown): unknown {
  if (!error || typeof error !== 'object') return undefined
  const response = (error as { response?: unknown }).response
  if (!response || typeof response !== 'object') return undefined
  return (response as { data?: unknown }).data
}

function extractValidationErrors(error: unknown): unknown {
  const data = responseData(error)
  if (!data || typeof data !== 'object') return undefined
  return (data as { detail?: unknown }).detail
}

function extractApiError(error: unknown): ApiErrorDetail | undefined {
  const data = responseData(error)
  if (!data || typeof data !== 'object') return undefined
  const detail = (data as { error?: unknown }).error
  if (!detail || typeof detail !== 'object') return undefined
  const candidate = detail as Partial<ApiErrorDetail>
  if (typeof candidate.code !== 'string' || typeof candidate.message !== 'string') {
    return undefined
  }
  return candidate as ApiErrorDetail
}
