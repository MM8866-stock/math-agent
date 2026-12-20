// 模块职责：私有条件组卷 API；保持原请求与取消信号，不自动重试或更换幂等键。

import type {
  ComposerIdentity,
  ComposerOptions,
  ComposerSubject,
  GenerateInput,
  GenerationResult,
  PaperListView,
  PaperView,
  SaveInput,
} from '@/features/paper-composer/types'
import { isRecord, isUuid } from '@/features/paper-composer/validation'
import { api } from './client'

function previewPath(id: string): string {
  return `/paper-composer/previews/${encodeURIComponent(id)}`
}

export async function generatePreview(body: GenerateInput, signal?: AbortSignal): Promise<GenerationResult> {
  return (await api.post<GenerationResult>('/paper-composer/previews', body, { signal })).data
}

export async function savePreview(id: string, body: SaveInput, signal?: AbortSignal): Promise<PaperView> {
  return (await api.post<PaperView>(`${previewPath(id)}/save`, body, { signal })).data
}

export async function getPreview(id: string, signal?: AbortSignal): Promise<PaperView> {
  return (await api.get<PaperView>(previewPath(id), { signal })).data
}

export async function getPaper(id: string, signal?: AbortSignal): Promise<PaperView> {
  return (await api.get<PaperView>(`/composed-papers/${encodeURIComponent(id)}`, { signal })).data
}

export async function listPapers(page: number, pageSize: number, signal?: AbortSignal): Promise<PaperListView> {
  return (await api.get<PaperListView>('/composed-papers', {
    params: { page, page_size: pageSize }, signal,
  })).data
}

export async function getComposerOptions(signal?: AbortSignal): Promise<ComposerOptions>
export async function getComposerOptions(subject: ComposerSubject, signal?: AbortSignal): Promise<ComposerOptions>
export async function getComposerOptions(
  subjectOrSignal?: ComposerSubject | AbortSignal,
  maybeSignal?: AbortSignal,
): Promise<ComposerOptions> {
  const subject = typeof subjectOrSignal === 'string' ? subjectOrSignal : undefined
  const signal = typeof subjectOrSignal === 'string' ? maybeSignal : subjectOrSignal
  const config = subject === 'english' || subject === 'physics' ? { params: { subject }, signal } : { signal }
  return (await api.get<ComposerOptions>('/paper-composer/options', config)).data
}

export async function getComposerIdentity(signal?: AbortSignal): Promise<ComposerIdentity> {
  const value: unknown = (await api.get<unknown>('/paper-composer/identity', { signal })).data
  if (!isRecord(value) || !isUuid(value.user_id) || (value.role !== 'user' && value.role !== 'admin')) {
    throw new Error('组卷身份响应无效')
  }
  return { user_id: value.user_id, role: value.role }
}
