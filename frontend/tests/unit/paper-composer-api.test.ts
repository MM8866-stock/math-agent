// 模块职责：组卷客户端封装单测（路径编码、signal/body 透传、DTO 与错误传播）。

import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '@/lib/api/client'
import {
  generatePreview,
  getComposerIdentity,
  getComposerOptions,
  getPaper,
  getPreview,
  listPapers,
  savePreview,
} from '@/lib/api/paper-composer'
import type { ComposerOptions } from '@/features/paper-composer/types'
import {
  generationResultA,
  previewA,
  requestKeyA,
  savedA,
  conditionsA,
} from '../paper-composer-fixtures'

const body = { request_key: requestKeyA, conditions: conditionsA }

function getCall(index = 0): { path: string; config?: { params?: unknown; signal?: unknown } } {
  const call = vi.mocked(api.get).mock.calls[index]
  return { path: call[0], config: call[1] }
}

function postCall(index = 0): { path: string; payload: unknown; config?: { signal?: unknown } } {
  const call = vi.mocked(api.post).mock.calls[index]
  return { path: call[0], payload: call[1], config: call[2] }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('paper composer client', () => {
  it('posts a generation body unchanged and returns the GenerationResult DTO', async () => {
    const signal = new AbortController().signal
    const spy = vi.spyOn(api, 'post').mockResolvedValue({ data: generationResultA })

    await expect(generatePreview(body, signal)).resolves.toEqual(generationResultA)

    const call = postCall()
    expect(call.path).toBe('/paper-composer/previews')
    expect(call.payload).toBe(body)
    expect(call.config?.signal).toBe(signal)
    expect(spy).toHaveBeenCalledTimes(1)
  })

  it('encodes ids and keeps the original save body and signal', async () => {
    const signal = new AbortController().signal
    const saveBody = { title: '测试保存卷', preview_hash: previewA.preview_hash }
    vi.spyOn(api, 'post').mockResolvedValue({ data: savedA })

    await expect(savePreview('preview/id 1', saveBody, signal)).resolves.toEqual(savedA)

    const call = postCall()
    expect(call.path).toBe('/paper-composer/previews/preview%2Fid%201/save')
    expect(call.payload).toBe(saveBody)
    expect(call.config?.signal).toBe(signal)
  })

  it('gets a preview by encoded id with the caller signal', async () => {
    const signal = new AbortController().signal
    vi.spyOn(api, 'get').mockResolvedValue({ data: previewA })

    await expect(getPreview('preview/id 1', signal)).resolves.toEqual(previewA)

    const call = getCall()
    expect(call.path).toBe('/paper-composer/previews/preview%2Fid%201')
    expect(call.config?.signal).toBe(signal)
  })

  it('gets a saved paper by encoded id with the caller signal', async () => {
    const signal = new AbortController().signal
    vi.spyOn(api, 'get').mockResolvedValue({ data: savedA })

    await expect(getPaper('paper/id 1', signal)).resolves.toEqual(savedA)

    const call = getCall()
    expect(call.path).toBe('/composed-papers/paper%2Fid%201')
    expect(call.config?.signal).toBe(signal)
  })

  it('lists papers with snake_case page_size and the caller signal', async () => {
    const signal = new AbortController().signal
    const page = { items: [], total: 0, page: 2, page_size: 50 }
    vi.spyOn(api, 'get').mockResolvedValue({ data: page })

    await expect(listPapers(2, 50, signal)).resolves.toEqual(page)

    const call = getCall()
    expect(call.path).toBe('/composed-papers')
    expect(call.config?.params).toEqual({ page: 2, page_size: 50 })
    expect(call.config?.signal).toBe(signal)
  })

  it('gets composer options without inventing a request body', async () => {
    const signal = new AbortController().signal
    const options: ComposerOptions = {
      subject: 'math',
      stage: 'high_school',
      question_types: ['choice', 'fill_blank', 'subjective', 'proof'],
      limits: { per_type_min: 0, per_type_max: 200, total_min: 1, total_max: 200 },
      taxonomies: [],
      difficulty_options: ['any'],
      scales: [],
    }
    const spy = vi.spyOn(api, 'get').mockResolvedValue({ data: options })

    await expect(getComposerOptions(signal)).resolves.toEqual(options)

    const call = getCall()
    expect(call.path).toBe('/paper-composer/options')
    expect(call.config?.signal).toBe(signal)
    expect(spy).toHaveBeenCalledTimes(1)
  })

  it('returns the identity projection and rejects malformed identities', async () => {
    const signal = new AbortController().signal
    const identity = { user_id: '00000000-0000-0000-0000-0000000000a1', role: 'user' }
    vi.spyOn(api, 'get').mockResolvedValueOnce({ data: identity })

    await expect(getComposerIdentity(signal)).resolves.toEqual(identity)
    expect(getCall().path).toBe('/paper-composer/identity')
    expect(getCall().config?.signal).toBe(signal)

    for (const bad of [
      { user_id: 'not-a-uuid', role: 'user' },
      { user_id: identity.user_id, role: 'owner' },
      { role: 'user' },
      { user_id: identity.user_id },
    ]) {
      vi.spyOn(api, 'get').mockResolvedValueOnce({ data: bad })
      await expect(getComposerIdentity()).rejects.toThrow()
    }
  })

  it('propagates 503, timeout and abort errors without retrying or swapping the request key', async () => {
    const errors = [
      { response: { status: 503, data: { code: 'SERVICE_UNAVAILABLE' } } },
      { code: 'ECONNABORTED', message: 'timeout' },
      Object.assign(new Error('aborted'), { name: 'AbortError' }),
    ]
    for (const error of errors) {
      vi.restoreAllMocks()
      const spy = vi.spyOn(api, 'post').mockRejectedValueOnce(error)
      await expect(generatePreview(body)).rejects.toBe(error)
      expect(spy).toHaveBeenCalledTimes(1)
      expect(postCall().payload).toBe(body)
      expect((postCall().payload as typeof body).request_key).toBe(requestKeyA)
    }
  })
})
