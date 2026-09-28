import { api } from './client'
import type {
  ActivateBindingDto,
  ChatBindingPurpose,
  EmbeddingRebuildDto,
  ModelBindingDto,
  ModelBindingPurposeDto,
  ModelProviderCreateDto,
  ModelProviderDto,
  ModelProviderModelDiscoveryRequestDto,
  ModelProviderModelsDto,
  ModelProviderProbeDto,
  ModelProviderProbeRequestDto,
  ModelProviderTestDto,
  ModelProviderUpdateDto,
  ReviewPolicyDto,
} from './types'

// 模型发现是同步请求，后端预算已放宽到 60 秒；前端要留出余量，
// 否则会在全局 30 秒超时处先断开、界面仍显示失败。
const MODEL_DISCOVERY_TIMEOUT_MS = 65 * 1000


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

export async function deleteModelBinding(bindingId: string, version: number) {
  await api.delete(`/settings/model-bindings/${bindingId}`, { params: { version } })
}

export async function testModelBinding(bindingId: string, version: number) {
  const { data } = await api.post<ModelBindingDto>(
    `/settings/model-bindings/${bindingId}/test`,
    { version },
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
