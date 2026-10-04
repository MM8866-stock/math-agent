// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/settings.ts）。

import { api, definedParams } from './client'
import type {
  ActivateBindingDto,
  ChatBindingPurpose,
  RecognitionPurpose,
  EmbeddingRebuildDto,
  ModelBindingDto,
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
} from './types'

// 模型发现是同步请求，后端预算已放宽到 60 秒；前端要留出余量，
// 否则会在全局 30 秒超时处先断开、界面仍显示失败。
const MODEL_DISCOVERY_TIMEOUT_MS = 65 * 1000

// 绑定测试在后端按绑定自己的预算执行（最长 300 秒）。前端超时必须比后端大，
// 否则后端仍在探测时界面就先报超时，显示与事实不一致。
const BINDING_TEST_TIMEOUT_MARGIN_MS = 15 * 1000
const BINDING_TIMEOUT_MAX_SECONDS = 300

/** 绑定没给有效预算时按 30 秒兜底，给正数时按绑定预算封顶 300 秒，统一加余量。 */
export function bindingTestTimeoutMs(
  parameters: { timeout_seconds?: number } | undefined,
): number {
  const seconds =
    typeof parameters?.timeout_seconds === 'number' && parameters.timeout_seconds > 0
      ? Math.min(parameters.timeout_seconds, BINDING_TIMEOUT_MAX_SECONDS)
      : 30
  return seconds * 1000 + BINDING_TEST_TIMEOUT_MARGIN_MS
}

export async function getReviewPolicy() {
  const { data } = await api.get<ReviewPolicyDto>('/settings/review-policy')
  return data
}

export async function updateReviewPolicy(payload: ReviewPolicyDto) {
  const { data } = await api.put<ReviewPolicyDto>('/settings/review-policy', payload)
  return data
}

export async function restoreReviewPolicy(version: number) {
  const { data } = await api.post<ReviewPolicyDto>(
    '/settings/review-policy/restore-defaults',
    { version },
  )
  return data
}

export async function getModelProviders() {
  const { data } = await api.get<ModelProviderDto[]>('/settings/model-providers')
  return data
}

export async function createModelProvider(payload: ModelProviderCreateDto) {
  const { data } = await api.post<ModelProviderDto>('/settings/model-providers', payload)
  return data
}

export async function probeModelProviderDraft(payload: ModelProviderProbeRequestDto) {
  const { data } = await api.post<ModelProviderProbeDto>(
    '/settings/model-providers/probe',
    payload,
    // 后端该探测的预算是网关默认 30 秒，前端留余量避免恰好撞线。
    { timeout: 40 * 1000 },
  )
  return data
}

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

export async function getModelProviderModels(providerId: string) {
  const { data } = await api.get<ModelProviderModelsDto>(
    `/settings/model-providers/${providerId}/models`,
    { timeout: MODEL_DISCOVERY_TIMEOUT_MS },
  )
  return data
}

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

export async function testModelProvider(providerId: string, version: number) {
  const { data } = await api.post<ModelProviderTestDto>(
    `/settings/model-providers/${providerId}/test`,
    { version },
  )
  return data
}

export async function disableModelProvider(providerId: string, version: number) {
  const { data } = await api.post<ModelProviderDto>(
    `/settings/model-providers/${providerId}/disable`,
    { version },
  )
  return data
}

export async function deleteModelProvider(providerId: string, version: number) {
  await api.delete(`/settings/model-providers/${providerId}`, { params: { version } })
}

export async function getModelBindings() {
  const { data } = await api.get<ModelBindingPurposeDto[]>('/settings/model-bindings')
  return data
}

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

/** 删除指定绑定（按版本号做并发校验），无返回体。 */
export async function deleteModelBinding(bindingId: string, version: number) {
  await api.delete(`/settings/model-bindings/${bindingId}`, { params: { version } })
}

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

export async function activateModelBinding(bindingId: string, version: number) {
  const { data } = await api.post<ActivateBindingDto>(
    `/settings/model-bindings/${bindingId}/activate`,
    { version },
  )
  return data
}

export async function deactivateModelBinding(bindingId: string, version: number) {
  const { data } = await api.post<ModelBindingDto>(
    `/settings/model-bindings/${bindingId}/deactivate`,
    { version },
  )
  return data
}

export async function reactivateModelBinding(bindingId: string, version: number) {
  const { data } = await api.post<ModelBindingDto>(
    `/settings/model-bindings/${bindingId}/reactivate`,
    { version },
  )
  return data
}

export async function getEmbeddingRebuild(rebuildId: string) {
  const { data } = await api.get<EmbeddingRebuildDto>(
    `/settings/embedding-rebuilds/${rebuildId}`,
  )
  return data
}

export async function cancelEmbeddingRebuild(rebuildId: string) {
  const { data } = await api.post<EmbeddingRebuildDto>(
    `/settings/embedding-rebuilds/${rebuildId}/cancel`,
  )
  return data
}

export async function retryEmbeddingFailures(rebuildId: string) {
  const { data } = await api.post<EmbeddingRebuildDto>(
    `/settings/embedding-rebuilds/${rebuildId}/retry-failures`,
  )
  return data
}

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
