// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/settings.ts）。
/**
 * 模块职责：系统设置接口封装（审核策略、模型服务商、模型绑定与向量重建）。
 */

import { api, definedParams } from './client'
import type {
  ActivateBindingDto,
  ChatBindingPurpose,
  RecognitionPurpose,
  EmbeddingRebuildDto,
  ModelAuditEventDto,
  ModelBindingDto,
  ModelBindingFallbackDto,
  ModelBindingPurposeDto,
  ModelPriceResultDto,
  ModelPriceUpdateDto,
  ModelProviderCreateDto,
  ModelProviderDto,
  ModelProviderModelDiscoveryRequestDto,
  ModelProviderModelsDto,
  ModelProviderProbeDto,
  ModelProviderProbeRequestDto,
  ModelProviderTestDto,
  ModelProviderUpdateDto,
  ModelUsageSort,
  ModelUsageSummaryDto,
  ModelUsageTaskDetailDto,
  ModelUsageTaskPageDto,
  ModelUsageWindow,
  ReviewPolicyDto,
  ProcessPolicyDto,
  ProcessPolicyUpdateDto,
  ZjwSessionDto,
} from './types'

// 模型发现是同步请求，后端预算已放宽到 60 秒；前端要留出余量，
// 否则会在全局 30 秒超时处先断开、界面仍显示失败。
const MODEL_DISCOVERY_TIMEOUT_MS = 65 * 1000

// 绑定测试在后端按绑定自己的预算执行（最长 300 秒）。前端超时必须比后端大，
// 否则后端仍在探测时界面就先报超时，显示与事实不一致。
const BINDING_TEST_TIMEOUT_MARGIN_MS = 15 * 1000
const BINDING_TIMEOUT_MAX_SECONDS = 300

/** 绑定没给有效预算时按后端探测上限 90 秒兜底，给正数时按绑定预算封顶 300 秒，统一加余量。 */
export function bindingTestTimeoutMs(
  parameters: { timeout_seconds?: number } | undefined,
): number {
  const seconds =
    typeof parameters?.timeout_seconds === 'number' && parameters.timeout_seconds > 0
      ? Math.min(parameters.timeout_seconds, BINDING_TIMEOUT_MAX_SECONDS)
      : 90
  return seconds * 1000 + BINDING_TEST_TIMEOUT_MARGIN_MS
}

/** 读取全局审核策略配置。 */
export async function getReviewPolicy() {
  const { data } = await api.get<ReviewPolicyDto>('/settings/review-policy')
  return data
}

/** 覆盖保存审核策略，返回保存后的配置。 */
export async function updateReviewPolicy(payload: ReviewPolicyDto) {
  const { data } = await api.put<ReviewPolicyDto>('/settings/review-policy', payload)
  return data
}

/** 按版本号把审核策略恢复为默认值，返回恢复后的配置。 */
export async function restoreReviewPolicy(version: number) {
  const { data } = await api.post<ReviewPolicyDto>(
    '/settings/review-policy/restore-defaults',
    { version },
  )
  return data
}

/** 读取组卷网登录态最近的巡检结果。 */
export async function getZjwSession(signal?: AbortSignal) {
  const { data } = await api.get<ZjwSessionDto>('/settings/zjw-session', { signal })
  return data
}

/** 立即巡检组卷网登录态并返回最新结果。 */
export async function checkZjwSession() {
  const { data } = await api.post<ZjwSessionDto>('/settings/zjw-session/check')
  return data
}

/** 获取全部模型服务商（含密钥掩码与连接状态）。 */
export async function getModelProviders() {
  const { data } = await api.get<ModelProviderDto[]>('/settings/model-providers')
  return data
}

/** 新建模型服务商，返回创建结果。 */
export async function createModelProvider(payload: ModelProviderCreateDto) {
  const { data } = await api.post<ModelProviderDto>('/settings/model-providers', payload)
  return data
}

/** 用草稿配置探测服务商连通性；超时单独放宽到 40 秒。 */
export async function probeModelProviderDraft(payload: ModelProviderProbeRequestDto) {
  const { data } = await api.post<ModelProviderProbeDto>(
    '/settings/model-providers/probe',
    payload,
    // 后端该探测的预算是网关默认 30 秒，前端留余量避免恰好撞线。
    { timeout: 40 * 1000 },
  )
  return data
}

/** 拉取服务商可用模型列表；该请求同步执行，超时单独放宽到 65 秒。 */
export async function discoverModelProviderModels(
  payload: ModelProviderModelDiscoveryRequestDto,
) {
  const { data } = await api.post<ModelProviderModelsDto>(
    '/settings/model-providers/discover-models',
    payload,
    { timeout: MODEL_DISCOVERY_TIMEOUT_MS },
  )
  return data
}

/** 读取已保存的服务商模型清单（含能力标记）。 */
export async function getModelProviderModels(providerId: string) {
  const { data } = await api.get<ModelProviderModelsDto>(
    `/settings/model-providers/${providerId}/models`,
    { timeout: MODEL_DISCOVERY_TIMEOUT_MS },
  )
  return data
}

/** 更新服务商配置，返回更新后的服务商。 */
export async function updateModelProvider(
  providerId: string,
  payload: ModelProviderUpdateDto,
) {
  const { data } = await api.patch<ModelProviderDto>(
    `/settings/model-providers/${providerId}`,
    payload,
  )
  return data
}

/** 按版本号测试服务商连通性（可指定已配置的单个模型），返回测试结果。 */
export async function testModelProvider(providerId: string, version: number, modelName?: string) {
  const { data } = await api.post<ModelProviderTestDto>(
    `/settings/model-providers/${providerId}/test`,
    modelName ? { version, model_name: modelName } : { version },
  )
  return data
}

/** 停用服务商，返回停用后的服务商。 */
export async function disableModelProvider(providerId: string, version: number) {
  const { data } = await api.post<ModelProviderDto>(
    `/settings/model-providers/${providerId}/disable`,
    { version },
  )
  return data
}

/** 重新启用已停用的服务商，返回启用后的服务商；不自动改动用途绑定。 */
export async function enableModelProvider(providerId: string, version: number) {
  const { data } = await api.post<ModelProviderDto>(
    `/settings/model-providers/${providerId}/enable`,
    { version },
  )
  return data
}

/** 获取模型服务商与用途绑定的真实审计变更记录（按时间倒序）。 */
export async function getModelAuditEvents(limit = 50) {
  const { data } = await api.get<ModelAuditEventDto[]>('/settings/model-audit-events', {
    params: { limit },
  })
  return data
}

/** 删除服务商（按版本号做并发校验），无返回体。 */
export async function deleteModelProvider(providerId: string, version: number) {
  await api.delete(`/settings/model-providers/${providerId}`, { params: { version } })
}

/** 获取各模型用途的绑定列表（含草稿与历史版本）。 */
export async function getModelBindings() {
  const { data } = await api.get<ModelBindingPurposeDto[]>('/settings/model-bindings')
  return data
}

/** 为题目向量用途创建绑定草稿，返回草稿绑定。 */
export async function createEmbeddingDraft(payload: {
  provider_id: string
  /** 服务商配置中标记为向量能力的模型 ID。 */
  model_name: string
}) {
  const { data } = await api.post<ModelBindingDto>(
    '/settings/model-bindings/question-embedding/drafts',
    payload,
  )
  return data
}

/** 独立检索向量配置：不复用去重配置，也不发起全库重建。 */
export async function createRetrievalEmbeddingDraft(payload: { provider_id: string; model_name: string }) {
  const { data } = await api.post<ModelBindingDto>(
    '/settings/model-bindings/question-retrieval-embedding/drafts', payload,
  )
  return data
}

/** 为对话类用途创建绑定草稿：切题走独立路由，其余走通用路由。 */
export async function createChatBindingDraft(
  purpose: ChatBindingPurpose,
  payload: {
    provider_id: string
    model_name: string
  },
) {
  // 切题有独立的稳定路由；裁剪三用途走按用途取值的通用草稿路由。
  const path = purpose === 'question_split'
    ? '/settings/model-bindings/question-split/drafts'
    : `/settings/model-bindings/${purpose}/drafts`
  const { data } = await api.post<ModelBindingDto>(path, payload)
  return data
}

/** 退休独立覆盖并恢复动态继承；保留历史版本，冲突由调用方展示。 */
export async function restoreRecognitionInheritance(purpose: RecognitionPurpose, version: number) {
  const { data } = await api.post<{ purpose: RecognitionPurpose; inherited_from: 'question_extract_vision' }>(
    `/settings/model-bindings/${purpose}/inherit`, { version },
  )
  return data
}

/** 删除指定绑定（按版本号与可选预期状态做并发校验），无返回体。 */
export async function deleteModelBinding(bindingId: string, version: number, expectedStatus?: string) {
  await api.delete(`/settings/model-bindings/${bindingId}`, {
    params: definedParams({ version, expected_status: expectedStatus }),
  })
}

/** 测试绑定可用性；默认超时按绑定预算加余量，避免先于后端报超时。 */
export async function testModelBinding(
  bindingId: string,
  version: number,
  timeoutMs: number = bindingTestTimeoutMs(undefined),
) {
  const { data } = await api.post<ModelBindingDto>(
    `/settings/model-bindings/${bindingId}/test`,
    { version },
    { timeout: timeoutMs },
  )
  return data
}

/** 启用绑定，返回启用结果（可能需要等待向量重建）。 */
export async function activateModelBinding(bindingId: string, version: number) {
  const { data } = await api.post<ActivateBindingDto>(
    `/settings/model-bindings/${bindingId}/activate`,
    { version },
  )
  return data
}

/** 停用绑定，返回停用后的绑定。 */
export async function deactivateModelBinding(bindingId: string, version: number) {
  const { data } = await api.post<ModelBindingDto>(
    `/settings/model-bindings/${bindingId}/deactivate`,
    { version },
  )
  return data
}

/** 重新启用此前停用的绑定，返回启用后的绑定。 */
export async function reactivateModelBinding(bindingId: string, version: number) {
  const { data } = await api.post<ModelBindingDto>(
    `/settings/model-bindings/${bindingId}/reactivate`,
    { version },
  )
  return data
}

/** 读取对话绑定的已审批备用降级模型；未配置时返回 null。 */
export async function getModelBindingFallback(bindingId: string) {
  const { data } = await api.get<ModelBindingFallbackDto | null>(
    `/settings/model-bindings/${bindingId}/fallback`,
  )
  return data
}

/** 设置或更新对话绑定的已审批备用降级模型。 */
export async function upsertModelBindingFallback(
  bindingId: string,
  payload: { provider_id: string; model_name: string },
) {
  const { data } = await api.put<ModelBindingFallbackDto>(
    `/settings/model-bindings/${bindingId}/fallback`,
    payload,
  )
  return data
}

/** 清除对话绑定的备用降级模型配置。 */
export async function deleteModelBindingFallback(bindingId: string) {
  await api.delete(`/settings/model-bindings/${bindingId}/fallback`)
}

/** 查询向量重建任务的进度。 */
export async function getEmbeddingRebuild(rebuildId: string) {
  const { data } = await api.get<EmbeddingRebuildDto>(
    `/settings/embedding-rebuilds/${rebuildId}`,
  )
  return data
}

/** 取消向量重建任务，返回最新任务状态。 */
export async function cancelEmbeddingRebuild(rebuildId: string) {
  const { data } = await api.post<EmbeddingRebuildDto>(
    `/settings/embedding-rebuilds/${rebuildId}/cancel`,
  )
  return data
}

/** 重试向量重建中失败的条目，返回最新任务状态。 */
export async function retryEmbeddingFailures(rebuildId: string) {
  const { data } = await api.post<EmbeddingRebuildDto>(
    `/settings/embedding-rebuilds/${rebuildId}/retry-failures`,
  )
  return data
}

/** 删除某个绑定版本已写入的向量，返回删除数量。 */
export async function deleteEmbeddingVectors(bindingId: string) {
  const { data } = await api.delete<{ binding_id: string; deleted_vectors: number }>(
    `/settings/embedding-versions/${bindingId}/vectors`,
  )
  return data
}

// ---------------------------------------------------------------------------
// 模型用量与费用统计
// ---------------------------------------------------------------------------

/** 读取用量总览：汇总、趋势、按用途与按模型分组。 */
export async function getModelUsageSummary(params: {
  window: ModelUsageWindow
  include_tests?: boolean
}) {
  const { data } = await api.get<ModelUsageSummaryDto>('/settings/model-usage/summary', {
    params: definedParams({ window: params.window, include_tests: params.include_tests || undefined }),
  })
  return data
}

/** 分页读取时间窗内有模型调用的全部导入任务。 */
export async function getModelUsageTasks(params: {
  window: ModelUsageWindow
  sort: ModelUsageSort
  page: number
  page_size: number
  include_tests?: boolean
}) {
  const { data } = await api.get<ModelUsageTaskPageDto>('/settings/model-usage/tasks', {
    params: definedParams({
      window: params.window,
      sort: params.sort,
      page: params.page,
      page_size: params.page_size,
      include_tests: params.include_tests || undefined,
    }),
  })
  return data
}

/** 读取单个导入任务的用量明细与逐次调用记录。 */
export async function getModelUsageTask(taskId: string) {
  const { data } = await api.get<ModelUsageTaskDetailDto>(
    `/settings/model-usage/tasks/${taskId}`,
  )
  return data
}

/** 保存模型单价，可选为此前未定价的调用补算费用。 */
export async function updateModelPrice(
  providerModelId: string,
  payload: ModelPriceUpdateDto,
) {
  const { data } = await api.put<ModelPriceResultDto>(
    `/settings/model-prices/${providerModelId}`,
    payload,
  )
  return data
}

/** 只读独立流程设置，不测试或启用模型。 */
export async function getProcessPolicies() {
  const { data } = await api.get<ProcessPolicyDto[]>('/settings/process-policies')
  return data
}

export async function getProcessPolicy(purpose: ChatBindingPurpose) {
  const { data } = await api.get<ProcessPolicyDto>(`/settings/process-policies/${purpose}`)
  return data
}

/** 只提交用户声明修改的字段，409 由表单显式处理，不自动覆盖。 */
export async function updateProcessPolicy(purpose: ChatBindingPurpose, payload: ProcessPolicyUpdateDto) {
  const { data } = await api.patch<ProcessPolicyDto>(`/settings/process-policies/${purpose}`, payload)
  return data
}
