// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/errors.ts）。
/**
 * 模块职责：把后端各类错误响应归一成界面可直接展示的错误视图。
 */

import type { ApiErrorDetail } from '@/lib/api/types'
import { toPurposeLabel } from './settings'


/** 统一的错误展示模型：中文文案、请求 ID 与冲突/权限/校验标记。 */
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
  RPC_UNAVAILABLE: '处理服务暂时不可用，尚未确认操作结果。',
  RPC_TIMEOUT: '等待处理服务响应超时，尚未确认操作结果。',
  RPC_CANCELLED: '与处理服务的请求连接已取消，尚未确认操作结果。',
  RPC_PROTOCOL_ERROR: '处理服务响应异常，尚未确认操作结果。',
  VALIDATION_ERROR: '提交的内容不符合要求，请按提示修正后重试。',
  VERSION_CONFLICT: '数据已被其他操作更新，请刷新后重试。',
  RESOURCE_NOT_FOUND: '请求的数据不存在或已被删除。',
  BATCH_ITEM_ORPHANED: '批次条目缺少关联的试卷或任务，无法继续原任务。',
  ZJW_SOURCE_RESTRICTED: '组卷网来源需要登录或访问受限，请检查登录状态和访问权限。',
  RESOURCE_IN_USE: '该数据仍被其他内容引用，暂时不能删除。',
  RESOURCE_ALREADY_EXISTS: '该名称或配置已存在，请更换后重试。',
  CONFIG_DISABLED: '所选配置或服务商已停用，请先启用后再操作。',
  RESULT_IS_CURRENT: '当前生效的处理结果不能删除。',
  PERMISSION_DENIED: '当前账号没有执行此操作的权限。',
  ACCESS_DENIED: '当前账号没有执行此操作的权限。',
  INVALID_TOKEN: '登录状态已失效，请重新登录。',
  FILE_TOO_LARGE: '文件大小超过限制，请选择更小的 PDF。',
  UNSUPPORTED_FORMAT: '仅支持 PDF 文件。',
  MIME_MISMATCH: '文件扩展名与实际内容不一致。',
  INVALID_FILE: '文件内容无效，请重新选择 PDF。',
  RATE_LIMITED: '请求过于频繁，请稍后重试。',
  CONFIG_UNAVAILABLE: '模型配置暂时不可用，请稍后重试。',
  QUESTION_RETRIEVAL_MODEL_UNAVAILABLE: '尚未启用可用的独立检索向量模型，请到模型服务中心的“题目初加工”中配置；不会回退为关键词检索。',
  QUESTION_RETRIEVAL_INDEX_UNAVAILABLE: '当前独立检索空间没有可用索引，请显式分析题目后重试；不会回退为关键词检索。',
  QUESTION_RETRIEVAL_QUERY_FAILED: '独立语义查询暂不可用，请检查检索模型连接后重试；不会回退为关键词检索。',
  BINDING_FAILED: '模型连接测试失败，请检查服务地址和配置。',
  MODEL_NOT_CONFIGURED: '所选模型配置不可用或尚未配置，请先在模型服务中检查配置。',
  SPLIT_MODEL_UNAVAILABLE: '尚未启用可用的切题模型，请先在模型服务中启用后再导入。',
  MODEL_UPSTREAM_UNAVAILABLE: '模型服务限流或不可用（含账号、额度问题），批量导入已暂停；确认服务恢复后再继续。',
  AI_REVIEW_FAILED: '独立 AI 审核报错，任务已暂停，请排查或待服务恢复后重试失败阶段。',
  TASK_NOT_RETRYABLE: '当前任务不支持直接重试，请刷新列表后核对状态。',
  EMBEDDING_NAMESPACE_QUARANTINED: '当前题目向量正在修复，检索和新导入暂不可用，请稍后重试。',
}

// 连接测试失败只回后端给出的稳定分类字符串（或 http_NNN 状态码），界面据此给出可行动提示。
// 绝不回显原始 message 或 details，避免把上游正文、密钥或内部字段写到界面上。
const CONNECTION_FAILURE_TEXT: Record<string, string> = {
  timeout: '请求超时，请确认服务可达或稍后重试。',
  connection_error: '无法连接到服务，请检查网络、域名和端口。',
  tls_error: 'TLS 握手失败，请检查 HTTPS 证书和接口地址。',
  request_failed: '请求失败，请确认接口地址、格式、请求头与密钥。',
  unauthorized: 'API Key 被拒绝，请编辑服务并替换密钥。',
  upstream_http_error: '服务返回 HTTP 错误，请确认接口格式、请求头与密钥。',
  upstream_http_4xx: '服务请求未被接受（HTTP 4xx），请确认接口地址、格式、请求头与密钥。',
  upstream_http_5xx: '服务返回服务器错误（HTTP 5xx），请稍后重试或联系服务提供方。',
  invalid_embedding_response: '向量响应不可用，请确认模型能力与维度。',
  invalid_chat_response: '没有返回可用文本，请确认模型支持当前接口格式。',
  incompatible_thinking_level: '所选模型不支持当前用途配置的思考强度（例如不允许关闭思考），请调整思考级别后重试。',
  invalid_model_list_response: '该服务返回的模型列表无法识别。',
  empty_model_list: '该服务返回的模型列表为空。',
  models_endpoint_not_found: '该服务没有可用的模型列表接口。',
  redirect_not_allowed: '服务返回重定向，安全网关不会跟随。',
  response_too_large: '响应超过安全上限。',
  provider_validation_failed: '接口地址格式无效或域名无法解析，请检查地址和端口。',
  provider_changed: '服务商配置已变化，请重新测试后再保存。',
  api_key_required_for_changed_endpoint: '接口地址变化后需要重新填写 API Key。',
  headers_required_for_changed_endpoint: '接口地址变化后需要重新填写或清除已保存的自定义请求头。',
  api_key_unreadable: '已保存密钥无法解密，请编辑服务并替换密钥。',
  cancelled: '测试已取消，请重新发起测试。',
  unexpected_error: '测试未完成，请稍后重试。',
}

// 常见状态码给具体提示；其余状态码只说明类别与码值，仍不带任何上游正文。
const HTTP_STATUS_TEXT: Record<number, string> = {
  400: '服务返回 HTTP 400，请求格式或参数不被接受，请确认接口格式与请求头。',
  401: 'API Key 被拒绝（HTTP 401），请编辑服务并替换密钥。',
  403: '服务拒绝访问（HTTP 403），请确认密钥权限、可用区域或接口白名单。',
  404: '接口地址不存在（HTTP 404），请确认地址、路径与模型名。',
  408: '服务响应超时（HTTP 408），请稍后重试。',
  429: '请求过于频繁（HTTP 429），请稍后重试或降低调用频率。',
}

function httpStatusText(status: number): string {
  const known = HTTP_STATUS_TEXT[status]
  if (known) return known
  if (status >= 500) return `服务返回服务器错误（HTTP ${status}），请稍后重试或联系服务提供方。`
  return `服务请求未被接受（HTTP ${status}），请确认接口地址、格式、请求头与密钥。`
}

/** 只认白名单分类与 http_NNN 状态码；其他字符串一律不展示，交给调用方的兜底文案。 */
export function connectionFailureText(reason: unknown): string | null {
  if (typeof reason !== 'string') return null
  const normalized = reason.trim()
  if (!normalized) return null
  if (normalized === 'http_5xx') return '服务返回服务器错误（HTTP 5xx），请稍后重试或联系服务提供方。'
  const status = /^http_([1-5]\d{2})$/.exec(normalized)
  if (status) return httpStatusText(Number(status[1]))
  return CONNECTION_FAILURE_TEXT[normalized] || null
}

/** 取 BINDING_FAILED 详情里的失败原因；只读这一个稳定字段，不碰其它 details。 */
function bindingFailureReason(details: unknown): unknown {
  if (!details || typeof details !== 'object') return null
  return (details as { failure_reason?: unknown }).failure_reason
}

/**
 * 取后端在 BINDING_FAILED 详情里写入的服务商版本（连接测试失败也会推进版本）。
 * 只接受正整数；冲突详情里的 current_version 等字段一律忽略，不做自动覆盖。
 */
export function versionFromFailureDetails(details: unknown): number | null {
  if (!details || typeof details !== 'object') return null
  const version = (details as { version?: unknown }).version
  return typeof version === 'number' && Number.isInteger(version) && version > 0 ? version : null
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
  username: '组卷网账号',
  password: '组卷网密码',
}

// 后端 pydantic 的英文 msg 是稳定口径，这里按关键片段翻成可执行的中文说明。
// 只根据字段名与规则生成文案，绝不回显字段值，避免把密钥写到界面上。
const VALIDATION_HINTS: { match: RegExp; text: string }[] = [
  {
    match: /absolute HTTP or HTTPS URL/i,
    text: '必须是以 http:// 或 https:// 开头的完整地址，例如 https://api.example.com/v1。',
  },
  { match: /must not contain credentials/i, text: '不能包含用户名或密码。' },
  {
    match: /query string or fragment/i,
    text: '不能带查询参数或 # 锚点，请只填服务基地址。',
  },
  { match: /control characters/i, text: '不能包含换行或控制字符。' },
  { match: /at least 8 characters/i, text: '至少需要 8 个字符。' },
  { match: /must not be empty|at least 1 character/i, text: '不能为空。' },
  { match: /string_too_long|at most|maximum size/i, text: '内容过长，请缩短后重试。' },
  { match: /field required|missing/i, text: '为必填项。' },
]

// 模型级校验（pydantic model_validator）没有字段名，loc 为空或只剩 "body"。
// 这类错误必须单独成文，否则既找不到对应输入框，也会被整条丢掉。
const MODEL_LEVEL_KEY = '__model__'

const MODEL_LEVEL_HINTS: { match: RegExp; text: string }[] = [
  {
    match: /at least one provider field must be changed/i,
    text: '没有检测到任何改动，请先修改再保存。',
  },
  {
    match: /api_key must be non-empty when replacing/i,
    text: '替换密钥时必须填写新的 API Key。',
  },
  {
    match: /confirm_replace_api_key/i,
    text: '替换密钥需要确认后才能提交。',
  },
  {
    match: /api_key requires replace_api_key/i,
    text: '修改密钥需要走「替换密钥」流程。',
  },
]

const APPROVAL_BLOCKER_HINTS: Record<string, string> = {
  missing_stem: '缺少题干，请对照原图补全题干。',
  missing_answer: '缺少答案，请核对原图是否有答案。',
  missing_solution: '缺少解析，请核对原图是否有解析。',
  missing_figure_reference: '题目中的图片引用缺失',
  missing_options: '选择题选项不完整',
  overlap: '切题区间存在重叠',
  gap: '切题区间可能存在遗漏',
  truncated_stem: '题干可能被截断',
  broken_options: '选项可能不完整',
  mineru_evidence_incomplete: '解析证据不完整',
  answer_expected_missing: '原卷有答案片段，但答案未识别，请对照来源核对。',
  solution_expected_missing: '原卷有解析片段，但解析未识别，请对照来源核对。',
  answer_source_ref_missing: '答案缺少来源片段引用，请对照来源核对。',
  solution_source_ref_missing: '解析缺少来源片段引用，请对照来源核对。',
  answer_source_state_conflict: '答案来源记录与原图不一致，请核对答案归属。',
  solution_source_state_conflict: '解析来源记录与原图不一致，请核对解析归属。',
  solution_figure_review_required: '解析配图需复核，请对照原解析确认有无漏图或错图。',
  missing_page_evidence: '缺少原页图像依据，请核对原卷。',
  option_labels_unresolved: '选项标签未能确定，请逐项核对。',
  option_labels_incomplete: '选项标签不完整，请核对选项顺序和数量。',
  option_prefix_unresolved: '选项开头的标签待核对。',
  figure_reference_invalid: '图文引用对应不上，请核对正文、选项和解析中指向的原图。',
  option_figure_invalid: '选项与配图的对应关系有疑问，请逐项核对。',
  answer_option_invalid: '答案与选项标签不一致，请对照原卷核对。',
  solution_figure_required: '请核对解析是否遗漏独立配图。若解析直接引用题干图，无需重复添加。',
  ai_review_figure_exclusion_unconfirmed: '重复图排除依据不足，已保留原图，请人工核对。',
  reviewed_source_changed: '上次审核后来源材料发生变化，请重新核对。',
  figure_duplicate_invalid: '重复图关系异常，请先恢复图片或核对来源。',
  reprint_unresolved: '疑似重复印刷的题干、选项、公式或配图尚未确认，请对照原卷人工核对。',
  figure_binding_unresolved: '配图与题目内容的对应关系待核对。',
  text_binding_unresolved: '文字片段归属待核对。',
  block_role_unresolved: '原图片段的用途待核对。',
  source_content_unavailable: '来源内容无法读取，请核对原卷。',
  ai_generated_provenance_invalid: '无法核实自动生成内容的来源，请人工核对。',
  option_identity_invalid: '选项标签无效或重复，请为每个选项设置正确且唯一的标签。',
  option_figure_missing: '纯图片选项缺少配图，请为对应选项绑定图片。',
  figure_asset_missing: '缺少原题配图，请对照原图补全配图。',
  figure_role_unresolved: '配图归属未确定，请标明图片属于题干、选项还是解析。',
  figure_asset_uncertain: '配图识别结果不确定，请对照原图核对配图与归属。',
  content_asset_formula_unconfirmed: '公式图尚未确认，请对照原图核对正文中的公式。',
  reparse_in_progress: '本题正在重解析，请等解析完成后刷新审核页。',
  source_crop_incomplete: '题目来源裁剪不完整，请返回裁剪审核补全范围。',
  source_structure_conflict: '题目来源结构有冲突，请对照原图核对题干、选项、答案与解析的归属。',
  unknown_question_type: '题型未确定，请选择正确的题型。',
  // 识别模型闭合清单代码（与后端 recognition_problems.MODEL_PROBLEM_CODES 对应）。
  stem_unreadable: '题干有缺字或模糊处，请对照原图逐字核对。',
  options_unreadable: '选项有缺字或模糊处，请对照原图逐字核对。',
  answer_unreadable: '答案或解析原图有缺字或模糊处，请对照原图逐字核对。',
  answer_source_unusable: '答案原图空白、无法打开或不属于本题，请核对答案来源。',
  content_cut_off: '原图疑似裁切不全，请检查题目是否被截断。',
  notes_uncertain: '备注看不清或归属不确定，请对照原图核对。',
  listening_audio_missing: '听力题缺少必需音频材料，请人工核对。',
  shared_material_missing: '题目缺少所依赖的共享语篇、词库或背景材料，请人工核对。',
  required_diagram_or_table_missing: '题目缺少所依赖的电路图、受力图、实验装置图或数据表格，请人工核对。',
  cross_source_ownership_unresolved: '跨来源片段归属无法唯一证明，请人工核对。',
  unclassified_problem: '识别模型报告了未归类的问题，请对照原图全面核对。',
}

export function reviewProblemLabel(code: string, fallback = '存在需要人工确认的质量问题'): string {
  return Object.hasOwn(APPROVAL_BLOCKER_HINTS, code) ? APPROVAL_BLOCKER_HINTS[code] : fallback
}

function candidateApprovalText(message: string): string | null {
  const match = /^Candidate content is not ready for approval: ([a-z][a-z0-9_]*(?:,[ \t]*[a-z][a-z0-9_]*)*)$/.exec(message)
  if (!match) return null
  const hints = new Set(match[1].split(',').map((item) => {
    const code = item.trim()
    return reviewProblemLabel(code, '有未识别的阻塞项，请刷新审核页后核对题目状态。')
  }))
  return `暂不能通过审核。${[...hints].join('')}`
}

// 服务地址格式或 DNS 解析的 BusinessError(VALIDATION_ERROR) 没有字段详情。
const SERVER_VALIDATION_HINTS: { match: RegExp; text: string }[] = [
  {
    match: /DNS resolution exceeded/i,
    text: '解析该 API 地址的域名超时，请确认域名可用后重试。',
  },
  {
    match: /hostname could not be resolved|did not resolve to an address/i,
    text: '无法解析该 API 地址的域名，请确认域名拼写、局域网连接和端口。',
  },
  {
    match: /resolved to an invalid IP/i,
    text: '该 API 地址的 DNS 解析结果无效，请检查地址或 DNS 配置。',
  },
  {
    match: /must use HTTP or HTTPS without userinfo, query, or fragment|Invalid model provider URL/i,
    text: 'API 地址必须是不含用户名密码、查询参数和 # 锚点的 http:// 或 https:// 地址。',
  },
  {
    match: /Changing api_url requires a new api_key/i,
    text: '接口地址变化后需要重新填写 API Key。',
  },
  {
    match: /Changing api_url requires re-entering or clearing saved custom headers/i,
    text: '接口地址变化后需要重新填写或清除已保存的自定义请求头。',
  },
]

function fieldName(loc: unknown): string | null {
  if (!Array.isArray(loc)) return null
  // loc 形如 ["body", "api_url"]；取最后一个字符串段作为字段名。
  for (let index = loc.length - 1; index >= 0; index -= 1) {
    const part = loc[index]
    if (typeof part === 'string' && part !== 'body') return part
  }
  // loc 为 [] 或 ["body"]：模型级校验错误，归到哨兵键而不是丢弃。
  return MODEL_LEVEL_KEY
}

function matchHint(
  hints: { match: RegExp; text: string }[],
  message: string,
): string | null {
  const hint = hints.find((item) => item.match.test(message))
  return hint ? hint.text : null
}

function hintText(message: string, field: string): string {
  if (field === MODEL_LEVEL_KEY) {
    return matchHint(MODEL_LEVEL_HINTS, message) || '提交的内容不符合要求，请检查后重试。'
  }
  return matchHint(VALIDATION_HINTS, message) || '填写的内容不符合要求。'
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
    fields[field] = hintText(rawMessage, field)
  }
  return fields
}

/** 模型级错误只输出正文；字段级错误带上界面标签，便于直接定位输入框。 */
function describeFields(fields: Record<string, string>): string {
  return Object.entries(fields)
    .map(([field, text]) => (
      field === MODEL_LEVEL_KEY ? text : `${FIELD_LABELS[field] || field}${text}`
    ))
    .join(' ')
}

/** 只从 RESOURCE_IN_USE 的白名单结构中拼出可行动中文说明，不回显原始文本。 */
function resourceInUseText(details: unknown): string | null {
  if (!details || typeof details !== 'object') return null
  const record = details as { reason?: unknown; affected_purposes?: unknown; job_count?: unknown }
  const jobCount = typeof record.job_count === 'number' && Number.isInteger(record.job_count) && record.job_count > 0
    ? `${record.job_count} 条`
    : ''
  if (record.reason === 'batch_has_active_jobs') {
    return `该批次仍有 ${jobCount}进行中的导入任务，请等待任务结束或取消后再删除批次。`
  }
  if (record.reason === 'batch_has_retained_jobs') {
    return `该批次仍关联 ${jobCount}已产出结果的导入任务，请先在导入任务列表中删除相关任务后再删除批次。`
  }
  const purposes = Array.isArray(record.affected_purposes)
    ? record.affected_purposes
        .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
        .map((item) => toPurposeLabel(item))
    : []
  const purposeList = purposes.length > 0 ? `（${purposes.join('、')}）` : ''
  if (record.reason === 'provider_protected_bindings') {
    return `该服务商正被运行中的用途配置使用${purposeList}，暂不可停用。`
  }
  if (record.reason === 'provider_must_be_disabled') {
    return '删除服务商前请先停用该服务商。'
  }
  if (record.reason === 'provider_has_bindings') {
    return `该服务商仍关联用途配置${purposeList}，请先删除对应绑定后再删除服务商。`
  }
  if (record.reason === 'zjw_renew_in_progress') {
    return '组卷网登录态正在自动续登，请稍后再试。'
  }
  if (record.reason === 'import_reprocess_running') {
    return '该导入仍有进行中的重处理任务，请待其完成后再删除或等待系统自动清理。'
  }
  return null
}

/** 按稳定分类映射 MODEL_NOT_CONFIGURED，避免非向量场景误提示「尚未配置题目向量模型」。 */
function modelNotConfiguredText(message: string): string {
  if (/embedding/i.test(message)) {
    return '尚未配置题目向量模型，请先在模型设置中完成配置。'
  }
  if (/服务商已停用|provider is disabled/i.test(message)) {
    return '绑定的模型服务商已停用，请先启用服务商或切换其他可用配置。'
  }
  if (/最大输出 tokens/i.test(message)) {
    return '请先在服务商连接中配置该模型的真实最大输出 tokens。'
  }
  if (/用途已停用/i.test(message)) {
    return '该模型用途已停用，请先在模型服务中恢复启用。'
  }
  return messages.MODEL_NOT_CONFIGURED
}

/** 按稳定错误文本映射 TASK_NOT_RETRYABLE，引导用户到正确入口。 */
function taskNotRetryableText(message: string): string | null {
  if (message === 'Use the batch item retry endpoint for manifest jobs') {
    return '批量清单任务请前往对应批量导入清单，从失败条目发起重试。'
  }
  if (message === 'Detached batch jobs cannot resume the import pipeline') {
    return '该任务所属批量清单已解绑或取消，不能直接重试。'
  }
  if (message === 'Review-only recovery cannot resume the import pipeline') {
    return '仅审核恢复任务不能继续常规导入流程，请改用审核恢复入口。'
  }
  if (message === 'AI review recovery no longer belongs to the current result') {
    return '该审核恢复任务已被更新结果替代，不能重试。'
  }
  if (message === 'Only failed import jobs may be retried') {
    return '当前任务状态不是失败，请刷新列表后核对。'
  }
  if (message === 'AI review recovery must resume on the original job') {
    return '该审核恢复任务需在原任务上继续处理。'
  }
  return null
}

/**
 * 把任意异常归一成界面可展示的错误视图。
 *
 * 返回:
 * 含中文文案、请求 ID 以及冲突/权限/校验标记的对象；无法识别时给通用失败文案。
 */
export function toErrorView(error: unknown): ErrorView {
  const detail = extractApiError(error)
  if (detail) {
    if (['RPC_UNAVAILABLE', 'RPC_TIMEOUT', 'RPC_CANCELLED', 'RPC_PROTOCOL_ERROR'].includes(detail.code)) {
      return {
        message: messages[detail.code],
        requestId: detail.request_id || undefined,
        conflict: false, forbidden: false, validation: false, fields: {},
      }
    }
    const validation = detail.code === 'VALIDATION_ERROR' || detail.code === 'PDF_ADMISSION_REJECTED'
    // BusinessError 的 details 可能就是 pydantic 错误数组；能解析就给字段级提示。
    const fields = validation ? toFieldMessages(detail.details) : {}
    const described = describeFields(fields)
    // 审核阻塞与地址校验没有对应的输入框，按各自的稳定消息格式给出提示。
    const approvalText = detail.code === 'VALIDATION_ERROR' && !described
      ? candidateApprovalText(detail.message)
      : null
    const serverText = validation && !described
      ? matchHint(SERVER_VALIDATION_HINTS, detail.message)
      : null
    // 连接测试失败只按白名单翻译原因，不显示后端 message 里的上游正文。
    const connectionText = detail.code === 'BINDING_FAILED'
      ? connectionFailureText(bindingFailureReason(detail.details))
      : null
    const inUseText = detail.code === 'RESOURCE_IN_USE'
      ? resourceInUseText(detail.details)
      : null
    const unconfiguredText = detail.code === 'MODEL_NOT_CONFIGURED'
      ? modelNotConfiguredText(detail.message)
      : null
    const notRetryableText = detail.code === 'TASK_NOT_RETRYABLE'
      ? taskNotRetryableText(detail.message)
      : null
    return {
      message: ['RECOGNITION_MODEL_UNAVAILABLE', 'PDF_ADMISSION_REJECTED'].includes(detail.code) && detail.message
        ? detail.message
        : connectionText || inUseText || unconfiguredText || notRetryableText || described || approvalText || serverText || messages[detail.code] || '操作失败，请稍后重试。',
      requestId: detail.request_id || undefined,
      conflict: detail.code === 'VERSION_CONFLICT',
      forbidden: detail.code === 'PERMISSION_DENIED' || detail.code === 'ACCESS_DENIED',
      validation,
      // fields 为空表示「没有可标注的输入框」，调用方据此决定是否提示检查表单。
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

export function batchItemRetryError(error: unknown): string {
  const detail = extractApiError(error)
  if (detail?.code === 'IDEMPOTENCY_CONFLICT') {
    if (detail.message === '原试卷已删除，请刷新清单后确认重建试卷') return detail.message
    if (detail.message === '条目仍关联试卷或任务，不能重建，请刷新清单') return detail.message
    if (detail.message === '原任务关联已变化，请刷新后重试') return detail.message
    if (detail.message === '失败记录已变化，请刷新后重新核对') return detail.message
    if (detail.message === '批次尚未开始处理，不能重试条目') return detail.message
    if (detail.message === 'Paper is already admitted by another item or has a valid import'
      || detail.message === '同来源试卷已有正式结果，不能补建') return '同来源试卷正在处理或已有正式结果，不能重复导入。'
    return '批次或试卷关联已变化，请刷新清单后核对。'
  }
  if (detail?.code === 'TASK_NOT_RETRYABLE') {
    if (detail.message === '清单试卷来源缺失或不一致，不能补建试卷') return detail.message
    if (detail.message === 'AI review recovery must resume on the original job') return '该审核恢复任务需在原任务上继续处理。'
    return '该条目无法重试，请刷新清单并核对条目状态和执行配置。'
  }
  return toErrorView(error).message
}

/** 按错误码取既有中文提示；未登记的错误码回落到调用方给的说明。 */
export function describeErrorCode(code: string, fallback: string): string {
  return messages[code] || fallback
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

// 只认 { error: { code, message } } 形状的业务错误；FastAPI 422 由调用方另走校验分支。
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
