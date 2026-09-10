import { api } from './client'
import type {
  ActivateBindingDto,
  EmbeddingRebuildDto,
  EmbeddingSimilarityDto,
  EmbeddingSimilarityRequest,
  ModelBindingDto,
  ModelBindingPurposeDto,
  ModelDiscoveryDto,
  ModelProviderCreateDto,
  ModelProviderDto,
  ModelProviderPresetDto,
  ModelProviderTestDto,
  ModelProviderUpdateDto,
  ReviewPolicyDto,
} from './types'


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

export async function getModelProviderPresets() {
  const { data } = await api.get<ModelProviderPresetDto[]>('/settings/model-provider-presets')
  return data
}

export async function getModelProviderModels(providerId: string) {
  const { data } = await api.get<ModelDiscoveryDto>(
    `/settings/model-providers/${providerId}/models`,
  )
  return data
}

export async function runEmbeddingSimilarity(payload: EmbeddingSimilarityRequest) {
  const { data } = await api.post<EmbeddingSimilarityDto>(
    '/settings/playground/embedding-similarity',
    payload,
  )
  return data
}

export async function createModelProvider(payload: ModelProviderCreateDto) {
  const { data } = await api.post<ModelProviderDto>('/settings/model-providers', payload)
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
}) {
  const { data } = await api.post<ModelBindingDto>(
    '/settings/model-bindings/question-embedding/drafts',
    payload,
  )
  return data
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
