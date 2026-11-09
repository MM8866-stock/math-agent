// 模块职责：保存见证（pendingSave）与过期重放的窄契约；复用真实 state/fixtures。

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  canSave,
  composerReducer,
  conditionKey,
  initialComposerState,
} from '@/features/paper-composer/state'
import type { ComposerEvent, ComposerState, SaveInput } from '@/features/paper-composer/types'
import {
  conditionsA,
  generationResultA,
  previewA,
  requestKeyA,
  savedA,
} from '../paper-composer-fixtures'

const PAPER_ID = previewA.id
const BODY: SaveInput = { title: '  测试保存卷  ', preview_hash: previewA.preview_hash }
const TRIMMED_BODY: SaveInput = { title: '测试保存卷', preview_hash: previewA.preview_hash }
const FRESH = new Date('2026-11-08T12:00:00Z')
const EXPIRED = new Date('2026-11-09T00:00:01Z')

function pendingOf(state: ComposerState): unknown {
  return (state as unknown as { pendingSave?: unknown }).pendingSave
}

function retryEvent(
  seq: number,
  overrides: Partial<{ paperId: string; body: SaveInput }> = {},
): ComposerEvent {
  return {
    type: 'saveRetryStarted',
    seq,
    paperId: PAPER_ID,
    body: BODY,
    ...overrides,
  } as unknown as ComposerEvent
}

function restoredEvent(
  pendingSave: { paperId: string; body: SaveInput } | null,
): ComposerEvent {
  return {
    type: 'previewRestored',
    conditionKey: conditionKey(conditionsA),
    paper: previewA,
    pendingSave,
  } as unknown as ComposerEvent
}

function stateWithPreview(): ComposerState {
  const drafted = composerReducer(initialComposerState(), {
    type: 'draftChanged',
    conditions: conditionsA,
  })
  const started = composerReducer(drafted, {
    type: 'generationStarted',
    seq: 1,
    conditionKey: conditionKey(conditionsA),
    requestKey: requestKeyA,
  })
  return composerReducer(started, {
    type: 'generationSucceeded',
    seq: 1,
    conditionKey: conditionKey(conditionsA),
    result: generationResultA,
  })
}

function startFreshSave(state: ComposerState): ComposerState {
  return composerReducer(state, {
    type: 'saveStarted',
    seq: 1,
    paperId: PAPER_ID,
    body: BODY,
  })
}

function failSave(state: ComposerState): ComposerState {
  return composerReducer(state, {
    type: 'saveFailed',
    seq: 1,
    paperId: PAPER_ID,
    error: '保存失败',
  })
}

function expire(): void {
  vi.setSystemTime(EXPIRED)
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(FRESH)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('paper composer save replay witness', () => {
  it('rejects expired saveStarted and saveRetryStarted without a pending witness', () => {
    const state = stateWithPreview()
    expire()

    const afterStart = composerReducer(state, {
      type: 'saveStarted',
      seq: 1,
      paperId: PAPER_ID,
      body: BODY,
    })
    expect(afterStart.save).toBeNull()
    expect(pendingOf(afterStart)).toBeNull()

    const afterRetry = composerReducer(state, retryEvent(1))
    expect(afterRetry.save).toBeNull()
    expect(pendingOf(afterRetry)).toBeNull()
    expect(canSave(state)).toBe(false)
  })

  it('keeps the witness after a failed fresh save and replays the same input past expiry', () => {
    let state = startFreshSave(stateWithPreview())
    expect(state.save).not.toBeNull()
    expect(pendingOf(state)).toEqual({ paperId: PAPER_ID, body: TRIMMED_BODY })

    state = failSave(state)
    expect(state.save).toBeNull()
    expect(pendingOf(state)).toEqual({ paperId: PAPER_ID, body: TRIMMED_BODY })

    expire()
    expect(canSave(state)).toBe(false)

    state = composerReducer(state, retryEvent(2))
    expect(state.save).toEqual({ seq: 2, paperId: PAPER_ID, body: TRIMMED_BODY })

    state = composerReducer(state, {
      type: 'saveSucceeded',
      seq: 2,
      paperId: PAPER_ID,
      saved: savedA,
    })
    expect(state.preview?.id).toBe(PAPER_ID)
    expect(state.preview?.state).toBe('saved')
    expect(state.save).toBeNull()
    expect(pendingOf(state)).toBeNull()
  })

  it('rejects retry with a wrong id, title, hash or non-increasing seq', () => {
    let state = startFreshSave(stateWithPreview())
    state = failSave(state)
    expire()

    expect(composerReducer(state, retryEvent(2, { paperId: previewA.id.replace(/0$/, '1') })).save).toBeNull()
    expect(composerReducer(state, retryEvent(2, {
      body: { title: '另一个标题', preview_hash: previewA.preview_hash },
    })).save).toBeNull()
    expect(composerReducer(state, retryEvent(2, {
      body: { title: '测试保存卷', preview_hash: 'b'.repeat(64) },
    })).save).toBeNull()
    expect(composerReducer(state, retryEvent(1)).save).toBeNull()

    const accepted = composerReducer(state, retryEvent(2))
    expect(accepted.save).not.toBeNull()
  })

  it('ignores duplicate retry while saving and stale success or failure', () => {
    let state = startFreshSave(stateWithPreview())
    state = failSave(state)
    expire()
    state = composerReducer(state, retryEvent(2))
    expect(state.save?.seq).toBe(2)

    expect(composerReducer(state, retryEvent(3)).save?.seq).toBe(2)

    const staleSuccess = composerReducer(state, {
      type: 'saveSucceeded',
      seq: 1,
      paperId: PAPER_ID,
      saved: savedA,
    })
    expect(staleSuccess.save?.seq).toBe(2)
    expect(staleSuccess.preview?.state).toBe('preview')

    const staleFailure = composerReducer(state, {
      type: 'saveFailed',
      seq: 1,
      paperId: PAPER_ID,
      error: '旧失败',
    })
    expect(staleFailure.save?.seq).toBe(2)
  })

  it('restores a valid pending witness and replays it after expiry', () => {
    let state = composerReducer(initialComposerState(), restoredEvent({
      paperId: PAPER_ID,
      body: BODY,
    }))
    expect(state.preview?.id).toBe(PAPER_ID)
    expect(pendingOf(state)).toEqual({ paperId: PAPER_ID, body: TRIMMED_BODY })

    expire()
    expect(canSave(state)).toBe(false)

    state = composerReducer(state, retryEvent(1))
    expect(state.save).not.toBeNull()

    state = composerReducer(state, {
      type: 'saveSucceeded',
      seq: 1,
      paperId: PAPER_ID,
      saved: savedA,
    })
    expect(state.preview?.state).toBe('saved')
    expect(pendingOf(state)).toBeNull()
  })

  it('does not restore a pending witness when the restored body hash differs', () => {
    const state = composerReducer(initialComposerState(), restoredEvent({
      paperId: PAPER_ID,
      body: { title: '测试保存卷', preview_hash: 'b'.repeat(64) },
    }))
    expect(pendingOf(state)).toBeNull()

    expire()
    expect(composerReducer(state, retryEvent(1)).save).toBeNull()
  })

  it('clears the witness on server invalidation and rejects retry', () => {
    let state = startFreshSave(stateWithPreview())
    state = failSave(state)
    expect(pendingOf(state)).not.toBeNull()

    state = composerReducer(state, {
      type: 'previewInvalidated',
      paperId: PAPER_ID,
      error: '预览已失效',
    })
    expect(state.invalidPreviewId).toBe(PAPER_ID)
    expect(pendingOf(state)).toBeNull()
    expect(composerReducer(state, retryEvent(2)).save).toBeNull()
  })

  it('rejects retry while a generation or a save is active', () => {
    const generating = composerReducer(stateWithPreview(), {
      type: 'generationStarted',
      seq: 2,
      conditionKey: conditionKey(conditionsA),
      requestKey: requestKeyA,
    })
    expect(generating.generation).not.toBeNull()
    expect(composerReducer(generating, retryEvent(1)).save).toBeNull()

    const saving = startFreshSave(stateWithPreview())
    expect(saving.save).not.toBeNull()
    expect(composerReducer(saving, retryEvent(2)).save?.seq).toBe(1)
  })
})
