// 模块职责：组卷刷新恢复记录测试（owner 命名空间、严格校验、恢复分支）。

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  clearRecovery,
  loadRecovery,
  recoverPreview,
  storeRecovery,
  type ComposerRecovery,
  type RecoveryClient,
} from '@/features/paper-composer/recovery'
import type { PaperView } from '@/features/paper-composer/types'
import {
  conditionsA,
  conditionsB,
  ownerA,
  ownerB,
  previewA,
  previewB,
  requestKeyA,
  savedA,
} from '../paper-composer-fixtures'

class MemoryStorage implements Storage {
  private readonly values = new Map<string, string>()

  get length(): number {
    return this.values.size
  }

  clear(): void {
    this.values.clear()
  }

  getItem(key: string): string | null {
    return this.values.get(key) ?? null
  }

  key(index: number): string | null {
    return Array.from(this.values.keys())[index] ?? null
  }

  removeItem(key: string): void {
    this.values.delete(key)
  }

  setItem(key: string, value: string): void {
    this.values.set(key, value)
  }
}

function recordA(overrides: Partial<ComposerRecovery> = {}): ComposerRecovery {
  return {
    version: 1,
    draft: conditionsA,
    generation: { request_key: requestKeyA, conditions: conditionsA },
    previewId: previewA.id,
    pendingSave: {
      paperId: previewA.id,
      body: { title: savedA.title, preview_hash: previewA.preview_hash },
    },
    ...overrides,
  }
}

function axiosError(status: number, code = 'ERROR', message = 'error'): unknown {
  return { response: { status, data: { code, message } } }
}

function makeClient(
  getPaper: (id: string) => Promise<PaperView>,
  getPreview: (id: string) => Promise<PaperView> = async () => previewA,
): RecoveryClient & {
  getPaper: ReturnType<typeof vi.fn>
  getPreview: ReturnType<typeof vi.fn>
} {
  return {
    getPaper: vi.fn(getPaper),
    getPreview: vi.fn(getPreview),
  } as unknown as RecoveryClient & {
    getPaper: ReturnType<typeof vi.fn>
    getPreview: ReturnType<typeof vi.fn>
  }
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-11-08T01:00:00Z'))
})

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((resolveFn, rejectFn) => {
    resolve = resolveFn
    reject = rejectFn
  })
  return { promise, resolve, reject }
}

afterEach(() => {
  vi.useRealTimers()
})

describe('recovery storage namespace', () => {
  it('stores per verified owner and never loads another owner record', () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA())
    storeRecovery(storage, ownerB, recordA({ previewId: previewB.id, pendingSave: null }))

    expect(storage.getItem(`paper-composer:v1:${ownerA}`)).not.toBeNull()
    expect(loadRecovery(storage, ownerA)?.previewId).toBe(previewA.id)
    expect(loadRecovery(storage, ownerB)?.previewId).toBe(previewB.id)

    clearRecovery(storage, ownerA)
    expect(loadRecovery(storage, ownerA)).toBeNull()
    expect(loadRecovery(storage, ownerB)?.previewId).toBe(previewB.id)
  })

  it('rejects non-UUID owner ids instead of guessing a namespace', () => {
    const storage = new MemoryStorage()
    expect(() => storeRecovery(storage, 'not-a-uuid', recordA())).toThrow()
    expect(() => loadRecovery(storage, 'not-a-uuid')).toThrow()
    expect(() => clearRecovery(storage, 'not-a-uuid')).toThrow()
  })

  it('projects only the allowed fields and copies instead of keeping references', () => {
    const storage = new MemoryStorage()
    const value = recordA() as ComposerRecovery & Record<string, unknown>
    value.items = [previewA.items[0]]
    value.stem_text = '不应落盘'
    value.preview_hash = previewA.preview_hash

    storeRecovery(storage, ownerA, value)
    const raw = storage.getItem(`paper-composer:v1:${ownerA}`)
    expect(raw).not.toBeNull()
    const parsed = JSON.parse(raw as string)
    expect(Object.keys(parsed).sort()).toEqual(
      ['draft', 'generation', 'pendingSave', 'previewId', 'version'].sort(),
    )
    expect(raw).not.toContain('不应落盘')
    expect(raw).not.toContain('stem_text')
    expect(raw).not.toContain('snapshot')

    value.draft = conditionsB
    value.pendingSave = null
    const loaded = loadRecovery(storage, ownerA)
    expect(loaded?.draft).toEqual(conditionsA)
    expect(loaded?.pendingSave?.body.title).toBe(savedA.title)

    if (loaded) loaded.draft = conditionsB
    expect(loadRecovery(storage, ownerA)?.draft).toEqual(conditionsA)
  })

  it('round-trips an estimated difficulty draft and generation', () => {
    const storage = new MemoryStorage()
    const estimated = { ...conditionsA, difficulty: 'estimated_hard' as const }
    const record = recordA({
      draft: estimated,
      generation: { request_key: requestKeyA, conditions: estimated },
    })

    storeRecovery(storage, ownerA, record)

    expect(loadRecovery(storage, ownerA)).toEqual(record)
  })

  it('clears its own key for corrupted or structurally invalid records', () => {
    const storage = new MemoryStorage()
    storage.setItem(`paper-composer:v1:${ownerA}`, '{not json')
    expect(loadRecovery(storage, ownerA)).toBeNull()
    expect(storage.getItem(`paper-composer:v1:${ownerA}`)).toBeNull()

    const invalidRecords: Array<Record<string, unknown>> = [
      { ...recordA(), version: 2 },
      { ...recordA(), draft: { ...conditionsA, counts: { choice: 0, fill_blank: 0, subjective: 0, proof: 0 } } },
      { ...recordA(), previewId: 'not-a-uuid' },
      {
        ...recordA(),
        pendingSave: { paperId: previewB.id, body: { title: 'x', preview_hash: previewA.preview_hash } },
      },
      {
        ...recordA(),
        pendingSave: { paperId: previewA.id, body: { title: '   ', preview_hash: previewA.preview_hash } },
      },
      {
        ...recordA(),
        pendingSave: { paperId: previewA.id, body: { title: 'x', preview_hash: 'A'.repeat(64) } },
      },
      { ...recordA(), generation: { request_key: 'not-a-uuid', conditions: conditionsA } },
      {
        ...recordA(),
        draft: {
          ...conditionsA,
          knowledge_mode: 'selected',
          taxonomy_version_id: null,
          knowledge_ids: [],
        },
      },
      { ...recordA(), draft: { ...conditionsA, counts: { ...conditionsA.counts, choice: 1.5 } } },
      { ...recordA(), draft: { ...conditionsA, counts: { ...conditionsA.counts, proof: -1 } } },
      { ...recordA(), draft: { ...conditionsA, difficulty: 'estimated_extreme' } },
    ]

    for (const invalid of invalidRecords) {
      storage.setItem(`paper-composer:v1:${ownerA}`, JSON.stringify(invalid))
      expect(loadRecovery(storage, ownerA)).toBeNull()
      expect(storage.getItem(`paper-composer:v1:${ownerA}`)).toBeNull()
    }
  })

  it('does not throw when the storage itself fails', () => {
    const failing = {
      get length() {
        return 0
      },
      clear: () => {
        throw new Error('clear failed')
      },
      getItem: () => {
        throw new Error('getItem failed')
      },
      key: () => null,
      removeItem: () => {
        throw new Error('removeItem failed')
      },
      setItem: () => {
        throw new Error('setItem failed')
      },
    } as Storage

    expect(loadRecovery(failing, ownerA)).toBeNull()
    expect(() => storeRecovery(failing, ownerA, recordA())).not.toThrow()
    expect(() => clearRecovery(failing, ownerA)).not.toThrow()
  })
})

describe('recoverPreview', () => {
  it('returns null when there is no record', async () => {
    const client = makeClient(async () => previewA)
    await expect(recoverPreview(new MemoryStorage(), ownerA, client)).resolves.toBeNull()
    expect(client.getPaper).not.toHaveBeenCalled()
  })

  it('returns pending for an unresolved generation without spending a new key', async () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA({ previewId: null, pendingSave: null }))
    const client = makeClient(async () => previewA)

    const result = await recoverPreview(storage, ownerA, client)
    expect(result?.status).toBe('pending')
    expect(client.getPaper).not.toHaveBeenCalled()
    expect(client.getPreview).not.toHaveBeenCalled()
    expect(loadRecovery(storage, ownerA)?.generation?.request_key).toBe(requestKeyA)
  })

  it('prefers the saved paper and clears the pending save without resending it', async () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA())
    const client = makeClient(async () => savedA)

    const result = await recoverPreview(storage, ownerA, client)
    expect(result?.status).toBe('restored')
    if (result?.status === 'restored') {
      expect(result.paper.id).toBe(savedA.id)
      expect(result.record.pendingSave).toBeNull()
    }
    expect(client.getPaper.mock.calls[0][0]).toBe(savedA.id)
    expect(result?.status === 'restored' ? result.paper.title : null).toBe(savedA.title)
    expect(client.getPreview).not.toHaveBeenCalled()
    expect(loadRecovery(storage, ownerA)?.pendingSave).toBeNull()
  })

  it('falls back to the preview on 404 and keeps the pending save', async () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA())
    const client = makeClient(
      async () => {
        throw axiosError(404, 'NOT_FOUND')
      },
      async () => previewA,
    )

    const result = await recoverPreview(storage, ownerA, client)
    expect(result?.status).toBe('restored')
    if (result?.status === 'restored') {
      expect(result.paper.id).toBe(previewA.id)
      expect(result.record.pendingSave?.body.title).toBe(savedA.title)
    }
    expect(loadRecovery(storage, ownerA)?.pendingSave?.body.title).toBe(savedA.title)
  })

  it('clears its own record for forbidden, expired and missing papers', async () => {
    const forbidden = new MemoryStorage()
    storeRecovery(forbidden, ownerA, recordA())
    const forbiddenResult = await recoverPreview(
      forbidden,
      ownerA,
      makeClient(async () => {
        throw axiosError(403, 'FORBIDDEN')
      }),
    )
    expect(forbiddenResult?.status).toBe('invalid')
    if (forbiddenResult?.status === 'invalid') expect(forbiddenResult.reason).toBe('forbidden')
    expect(loadRecovery(forbidden, ownerA)).toBeNull()

    const expired = new MemoryStorage()
    storeRecovery(expired, ownerA, recordA())
    const expiredResult = await recoverPreview(
      expired,
      ownerA,
      makeClient(async () => {
        throw axiosError(409, 'SNAPSHOT_EXPIRED')
      }),
    )
    expect(expiredResult?.status).toBe('invalid')
    if (expiredResult?.status === 'invalid') expect(expiredResult.reason).toBe('expired')
    expect(loadRecovery(expired, ownerA)).toBeNull()

    const missing = new MemoryStorage()
    storeRecovery(missing, ownerA, recordA())
    const missingResult = await recoverPreview(
      missing,
      ownerA,
      makeClient(async () => {
        throw axiosError(404, 'NOT_FOUND')
      }, async () => {
        throw axiosError(404, 'NOT_FOUND')
      }),
    )
    expect(missingResult?.status).toBe('invalid')
    if (missingResult?.status === 'invalid') expect(missingResult.reason).toBe('missing')
    expect(loadRecovery(missing, ownerA)).toBeNull()
  })

  it('keeps the record on network, timeout and abort failures', async () => {
    for (const error of [
      new Error('Network Error'),
      { code: 'ECONNABORTED', message: 'timeout' },
      Object.assign(new Error('aborted'), { name: 'AbortError' }),
    ]) {
      const storage = new MemoryStorage()
      storeRecovery(storage, ownerA, recordA())
      const result = await recoverPreview(
        storage,
        ownerA,
        makeClient(async () => {
          throw error
        }),
      )
      expect(result?.status).toBe('network')
      expect(loadRecovery(storage, ownerA)?.previewId).toBe(previewA.id)
    }
  })

  it('clears the record on 401 just like 403', async () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA())
    const result = await recoverPreview(
      storage,
      ownerA,
      makeClient(async () => {
        throw axiosError(401, 'UNAUTHORIZED')
      }),
    )
    expect(result?.status).toBe('invalid')
    if (result?.status === 'invalid') expect(result.reason).toBe('forbidden')
    expect(loadRecovery(storage, ownerA)).toBeNull()
  })

  it('keeps the record when a same-id saved paper has a different hash or title', async () => {
    const mismatches = [
      { ...savedA, preview_hash: 'b'.repeat(64) },
      { ...savedA, title: '另一个标题' },
    ]
    for (const paper of mismatches) {
      const storage = new MemoryStorage()
      storeRecovery(storage, ownerA, recordA())
      const result = await recoverPreview(storage, ownerA, makeClient(async () => paper))
      // 同一张卷但摘要或标题对不上：不能当作已确认保存，也不得丢弃原待保存输入。
      expect(result?.status).toBe('unknown')
      expect(loadRecovery(storage, ownerA)).toEqual(recordA())
    }
  })
  it('keeps the original pending save key on 503 and retries with the same input', async () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA())
    const result = await recoverPreview(
      storage,
      ownerA,
      makeClient(async () => {
        throw axiosError(503, 'SERVICE_UNAVAILABLE')
      }),
    )
    expect(result?.status).toBe('network')
    const kept = loadRecovery(storage, ownerA)
    expect(kept?.pendingSave?.paperId).toBe(previewA.id)
    expect(kept?.pendingSave?.body.preview_hash).toBe(previewA.preview_hash)
    expect(kept?.pendingSave?.body.title).toBe(savedA.title)
  })

  it('treats a wrong paper id as unknown and keeps the record, but clears an expired preview', async () => {
    const wrong = new MemoryStorage()
    storeRecovery(wrong, ownerA, recordA())
    const wrongResult = await recoverPreview(
      wrong,
      ownerA,
      makeClient(async () => previewB),
    )
    // HTTP 成功但卷不是记录里的那张：无法确认，保留原五字段记录供显式重试。
    expect(wrongResult?.status).toBe('unknown')
    expect(loadRecovery(wrong, ownerA)).toEqual(recordA())

    const expired = new MemoryStorage()
    storeRecovery(expired, ownerA, recordA())
    const expiredResult = await recoverPreview(
      expired,
      ownerA,
      makeClient(
        async () => {
          throw axiosError(404, 'NOT_FOUND')
        },
        async () => ({ ...previewA, expires_at: '2026-11-07T23:59:59Z' }),
      ),
    )
    expect(expiredResult?.status).toBe('invalid')
    if (expiredResult?.status === 'invalid') expect(expiredResult.reason).toBe('expired')
    expect(loadRecovery(expired, ownerA)).toBeNull()
  })

  it('discards a late response after the user cleared recovery', async () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA())
    const pending = deferred<PaperView>()
    const resultPromise = recoverPreview(storage, ownerA, makeClient(() => pending.promise))

    clearRecovery(storage, ownerA)
    pending.resolve(savedA)

    await expect(resultPromise).resolves.toBeNull()
    expect(loadRecovery(storage, ownerA)).toBeNull()
  })

  it('does not let a late response overwrite a newer record for the same owner', async () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA())
    const pending = deferred<PaperView>()
    const resultPromise = recoverPreview(storage, ownerA, makeClient(() => pending.promise))

    const newer = recordA({ previewId: previewB.id, pendingSave: null, draft: conditionsB })
    storeRecovery(storage, ownerA, newer)
    pending.resolve(savedA)

    await expect(resultPromise).resolves.toBeNull()
    expect(loadRecovery(storage, ownerA)?.previewId).toBe(previewB.id)
  })

  it('clears the record for the real nested 409 error envelope', async () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA())
    const result = await recoverPreview(
      storage,
      ownerA,
      makeClient(async () => {
        throw {
          response: {
            status: 409,
            data: { error: { code: 'SNAPSHOT_EXPIRED', message: '组卷预览已过期' } },
          },
        }
      }),
    )
    expect(result?.status).toBe('invalid')
    if (result?.status === 'invalid') expect(result.reason).toBe('expired')
    expect(loadRecovery(storage, ownerA)).toBeNull()
  })

  it('does not leak another owner record when switching accounts', async () => {
    const storage = new MemoryStorage()
    storeRecovery(storage, ownerA, recordA())
    const client = makeClient(async () => previewA)

    await expect(recoverPreview(storage, ownerB, client)).resolves.toBeNull()
    expect(client.getPaper).not.toHaveBeenCalled()
    expect(loadRecovery(storage, ownerA)?.previewId).toBe(previewA.id)
  })
})
