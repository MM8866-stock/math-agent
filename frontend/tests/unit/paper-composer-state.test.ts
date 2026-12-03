// 模块职责：组卷纯状态机测试（条件键、生成/保存竞态、可保存边界）。

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  canSave,
  composerReducer,
  conditionKey,
  initialComposerState,
  type ComposerEvent,
  type ComposerState,
} from '@/features/paper-composer/state'
import type { ComposerConditions } from '@/features/paper-composer/types'
import {
  conditionsA,
  conditionsB,
  countsA,
  generationResultA,
  generationResultB,
  previewA,
  previewB,
  requestKeyA,
  requestKeyB,
  savedA,
} from '../paper-composer-fixtures'

const keyA = conditionKey(conditionsA)
const keyB = conditionKey(conditionsB)

function loadedA(): ComposerState {
  let state = composerReducer(initialComposerState(), {
    type: 'draftChanged',
    conditions: conditionsA,
  })
  state = composerReducer(state, {
    type: 'generationStarted',
    seq: 1,
    conditionKey: keyA,
    requestKey: requestKeyA,
  })
  return composerReducer(state, {
    type: 'generationSucceeded',
    seq: 1,
    conditionKey: keyA,
    result: generationResultA,
  })
}

function startB(state: ComposerState): ComposerState {
  const changed = composerReducer(state, {
    type: 'draftChanged',
    conditions: conditionsB,
  })
  return composerReducer(changed, {
    type: 'generationStarted',
    seq: 2,
    conditionKey: keyB,
    requestKey: requestKeyB,
  })
}

function startSaveA(state: ComposerState, seq = 1): ComposerState {
  return composerReducer(state, {
    type: 'saveStarted',
    seq,
    paperId: previewA.id,
    body: { title: savedA.title, preview_hash: previewA.preview_hash },
  })
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-11-08T01:00:00Z'))
})

afterEach(() => {
  vi.useRealTimers()
})

describe('conditionKey', () => {
  it('uses a fixed field order, sorted unique knowledge ids and ignores request_key', () => {
    const reordered = {
      counts: { ...conditionsA.counts },
      difficulty: 'any',
      knowledge_ids: ['kp-b', 'kp-a', 'kp-a'],
      taxonomy_version_id: 'tax-1',
      knowledge_mode: 'selected',
    } as ComposerConditions

    const canonical = {
      knowledge_mode: 'selected',
      taxonomy_version_id: 'tax-1',
      knowledge_ids: ['kp-a', 'kp-b'],
      difficulty: 'any',
      counts: { choice: 1, fill_blank: 0, subjective: 0, proof: 0 },
    } as ComposerConditions

    expect(conditionKey(reordered)).toBe(conditionKey(canonical))
    expect(conditionKey(canonical)).not.toContain('request_key')
    expect(conditionKey(conditionsA)).not.toBe(keyB)
  })

  it('distinguishes estimated difficulty from any without changing the other fields', () => {
    const estimated = { ...conditionsA, difficulty: 'estimated_medium' as const }
    expect(conditionKey(estimated)).not.toBe(conditionKey(conditionsA))
    expect(conditionKey(estimated)).toBe(conditionKey({ ...estimated, counts: { ...estimated.counts } }))
  })
})

describe('initialComposerState', () => {
  it('defaults to all scope with the documented limits and no active operation', () => {
    const state = initialComposerState()
    expect(state.draft).toEqual({
      knowledge_mode: 'all',
      taxonomy_version_id: null,
      knowledge_ids: [],
      difficulty: 'any',
      counts: { choice: 5, fill_blank: 5, subjective: 2, proof: 0 },
    })
    expect(state.draftConditionKey).toBe(conditionKey(state.draft))
    expect(state.requestSeq).toBe(0)
    expect(state.generation).toBeNull()
    expect(state.lastGeneration).toBeNull()
    expect(state.preview).toBeNull()
    expect(state.previewConditionKey).toBeNull()
    expect(state.resultStatus).toBeNull()
    expect(state.counts).toBeNull()
    expect(state.saveSeq).toBe(0)
    expect(state.save).toBeNull()
    expect(state.invalidPreviewId).toBeNull()
    expect(state.error).toBeNull()
    expect(canSave(state)).toBe(false)
  })
})

describe('generation lifecycle', () => {
  it('lets A be saved, then blocks saving after the draft changes to B', () => {
    let state = loadedA()
    expect(canSave(state)).toBe(true)

    state = composerReducer(state, { type: 'draftChanged', conditions: conditionsB })
    expect(state.preview?.id).toBe(previewA.id)
    expect(state.previewConditionKey).toBe(keyA)
    expect(canSave(state)).toBe(false)

    state = composerReducer(state, { type: 'draftChanged', conditions: conditionsA })
    expect(canSave(state)).toBe(true)
  })

  it('keeps the old preview while B is in flight and ignores late A results', () => {
    const inFlightB = startB(loadedA())
    expect(inFlightB.preview?.id).toBe(previewA.id)
    expect(inFlightB.previewConditionKey).toBe(keyA)
    expect(inFlightB.generation?.seq).toBe(2)
    expect(canSave(inFlightB)).toBe(false)

    const lateSuccess = composerReducer(inFlightB, {
      type: 'generationSucceeded',
      seq: 1,
      conditionKey: keyA,
      result: generationResultA,
    })
    expect(lateSuccess).toEqual(inFlightB)

    const lateFailure = composerReducer(inFlightB, {
      type: 'generationFailed',
      seq: 1,
      error: '旧请求失败',
    })
    expect(lateFailure).toEqual(inFlightB)
  })

  it('retains the A preview and its signature when B fails', () => {
    let state = startB(loadedA())
    state = composerReducer(state, {
      type: 'generationFailed',
      seq: 2,
      error: '网络中断',
    })

    expect(state.preview?.id).toBe(previewA.id)
    expect(state.preview?.preview_hash).toBe(previewA.preview_hash)
    expect(state.previewConditionKey).toBe(keyA)
    expect(state.generation).toBeNull()
    expect(state.lastGeneration).toEqual({
      seq: 2,
      conditionKey: keyB,
      requestKey: requestKeyB,
    })
    expect(canSave(state)).toBe(false)
  })

  it('accepts B only after its matching success and then allows saving', () => {
    let state = startB(loadedA())
    state = composerReducer(state, {
      type: 'generationSucceeded',
      seq: 2,
      conditionKey: keyB,
      result: generationResultB,
    })

    expect(state.preview?.id).toBe(previewB.id)
    expect(state.previewConditionKey).toBe(keyB)
    expect(state.resultStatus).toBe('complete')
    expect(canSave(state)).toBe(true)

    state = composerReducer(state, { type: 'draftChanged', conditions: conditionsA })
    expect(canSave(state)).toBe(false)
  })

  it('ignores a success whose condition key does not match the active request', () => {
    const state = startB(loadedA())
    const mismatched = composerReducer(state, {
      type: 'generationSucceeded',
      seq: 2,
      conditionKey: keyA,
      result: generationResultA,
    })
    expect(mismatched).toEqual(state)
  })
})

describe('save lifecycle', () => {
  it('blocks duplicate saves while one is active and applies only the matching save', () => {
    let state = startSaveA(loadedA())
    expect(state.save).toEqual({
      seq: 1,
      paperId: previewA.id,
      body: { title: savedA.title, preview_hash: previewA.preview_hash },
    })
    expect(canSave(state)).toBe(false)

    const duplicate = composerReducer(state, {
      type: 'saveStarted',
      seq: 2,
      paperId: previewA.id,
      body: { title: savedA.title, preview_hash: previewA.preview_hash },
    })
    expect(duplicate).toEqual(state)

    state = composerReducer(state, {
      type: 'saveSucceeded',
      seq: 1,
      paperId: previewA.id,
      saved: savedA,
    })
    expect(state.preview?.id).toBe(previewA.id)
    expect(state.preview?.state).toBe('saved')
    expect(state.save).toBeNull()
    expect(canSave(state)).toBe(false)
  })

  it('ignores stale save sequence numbers and save results for another paper', () => {
    const state = startSaveA(loadedA())
    const staleSeq = composerReducer(state, {
      type: 'saveSucceeded',
      seq: 0,
      paperId: previewA.id,
      saved: savedA,
    })
    expect(staleSeq).toEqual(state)

    const otherPaper = composerReducer(state, {
      type: 'saveSucceeded',
      seq: 1,
      paperId: previewB.id,
      saved: { ...savedA, id: previewB.id },
    })
    expect(otherPaper).toEqual(state)

    const otherPaperFailure = composerReducer(state, {
      type: 'saveFailed',
      seq: 1,
      paperId: previewB.id,
      error: '别的卷失败',
    })
    expect(otherPaperFailure).toEqual(state)
  })

  it('clears the active save after its own failure without losing the preview', () => {
    let state = startSaveA(loadedA())
    state = composerReducer(state, {
      type: 'saveFailed',
      seq: 1,
      paperId: previewA.id,
      error: '保存失败',
    })
    expect(state.save).toBeNull()
    expect(state.preview?.id).toBe(previewA.id)
    expect(state.preview?.state).toBe('preview')
    expect(canSave(state)).toBe(true)
  })

  it('rejects a saveStarted that does not match the current preview id or hash', () => {
    const state = loadedA()
    const wrongId = composerReducer(state, {
      type: 'saveStarted',
      seq: 1,
      paperId: previewB.id,
      body: { title: savedA.title, preview_hash: previewA.preview_hash },
    })
    expect(wrongId.save).toBeNull()

    const wrongHash = composerReducer(state, {
      type: 'saveStarted',
      seq: 1,
      paperId: previewA.id,
      body: { title: savedA.title, preview_hash: 'b'.repeat(64) },
    })
    expect(wrongHash.save).toBeNull()
  })
})

describe('canSave boundaries', () => {
  it('uses the fixed clock and the preview expiry, not the fixture wall time', () => {
    const state = loadedA()
    expect(canSave(state)).toBe(true)

    vi.setSystemTime(new Date('2026-11-09T00:00:01Z'))
    expect(canSave(state)).toBe(false)
  })

  it('requires a 64-char lowercase hex preview hash', () => {
    const upper = loadedA()
    upper.preview = { ...previewA, preview_hash: 'A'.repeat(64) }
    expect(canSave(upper)).toBe(false)

    const short = loadedA()
    short.preview = { ...previewA, preview_hash: 'a'.repeat(63) }
    expect(canSave(short)).toBe(false)
  })

  const zeroCounts = {
    choice: { requested: 1, available: 0, actual: 0, shortfall: 1 },
    fill_blank: { requested: 0, available: 0, actual: 0, shortfall: 0 },
    subjective: { requested: 0, available: 0, actual: 0, shortfall: 0 },
    proof: { requested: 0, available: 0, actual: 0, shortfall: 0 },
  }

  it('never saves an empty result or a saved paper', () => {
    let empty = composerReducer(initialComposerState(), {
      type: 'draftChanged',
      conditions: conditionsA,
    })
    empty = composerReducer(empty, {
      type: 'generationStarted',
      seq: 1,
      conditionKey: keyA,
      requestKey: requestKeyA,
    })
    empty = composerReducer(empty, {
      type: 'generationSucceeded',
      seq: 1,
      conditionKey: keyA,
      result: { result_status: 'empty', counts: zeroCounts, preview: null },
    })
    expect(empty.preview).toBeNull()
    expect(empty.resultStatus).toBe('empty')
    expect(canSave(empty)).toBe(false)

    const saved = composerReducer(loadedA(), {
      type: 'previewRestored',
      conditionKey: keyA,
      paper: savedA,
    })
    expect(saved.preview?.state).toBe('saved')
    expect(canSave(saved)).toBe(false)
  })

  it('refuses an empty result that carries actual counts or a preview', () => {
    const start = composerReducer(initialComposerState(), {
      type: 'draftChanged',
      conditions: conditionsA,
    })
    const inFlight = composerReducer(start, {
      type: 'generationStarted',
      seq: 1,
      conditionKey: keyA,
      requestKey: requestKeyA,
    })

    const withActual = composerReducer(inFlight, {
      type: 'generationSucceeded',
      seq: 1,
      conditionKey: keyA,
      result: {
        result_status: 'empty',
        counts: { ...zeroCounts, choice: { ...zeroCounts.choice, actual: 1 } },
        preview: null,
      },
    })
    expect(canSave(withActual)).toBe(false)

    const withPreview = composerReducer(inFlight, {
      type: 'generationSucceeded',
      seq: 1,
      conditionKey: keyA,
      result: { result_status: 'empty', counts: zeroCounts, preview: previewA },
    })
    expect(canSave(withPreview)).toBe(false)
  })

  it('blocks only the locally invalidated preview id', () => {
    let state = loadedA()
    state = composerReducer(state, {
      type: 'previewInvalidated',
      paperId: previewA.id,
      error: '来源冲突',
    })
    expect(canSave(state)).toBe(false)

    state = startB(state)
    state = composerReducer(state, {
      type: 'generationSucceeded',
      seq: 2,
      conditionKey: keyB,
      result: generationResultB,
    })
    expect(state.preview?.id).toBe(previewB.id)
    expect(canSave(state)).toBe(true)
  })
})

describe('previewRestored', () => {
  it('restores a matching paper but ignores a mismatched condition key', () => {
    const restored = composerReducer(initialComposerState(), {
      type: 'previewRestored',
      conditionKey: keyA,
      paper: previewA,
    })
    expect(restored.preview?.id).toBe(previewA.id)
    expect(restored.previewConditionKey).toBe(keyA)
    expect(restored.draftConditionKey).toBe(keyA)
    expect(canSave(restored)).toBe(true)

    const mismatched = composerReducer(initialComposerState(), {
      type: 'previewRestored',
      conditionKey: keyB,
      paper: previewA,
    })
    expect(mismatched.preview).toBeNull()
  })
})

describe('validity boundaries', () => {
  function withPreview(state: ComposerState, conditions: ComposerConditions): ComposerState {
    return {
      ...state,
      draft: conditions,
      draftConditionKey: conditionKey(conditions),
      preview: { ...previewA, conditions },
      previewConditionKey: conditionKey(conditions),
    }
  }

  it('refuses a selected scope without a taxonomy version or knowledge ids', () => {
    const emptyIds = {
      ...conditionsA,
      knowledge_mode: 'selected',
      taxonomy_version_id: null,
      knowledge_ids: [],
    } as ComposerConditions
    expect(canSave(withPreview(loadedA(), emptyIds))).toBe(false)

    const noTaxonomy = {
      ...conditionsA,
      knowledge_mode: 'selected',
      taxonomy_version_id: null,
      knowledge_ids: ['kp-1'],
    } as ComposerConditions
    expect(canSave(withPreview(loadedA(), noTaxonomy))).toBe(false)

    const valid = {
      ...conditionsA,
      knowledge_mode: 'selected',
      taxonomy_version_id: '11111111-1111-4111-8111-111111111111',
      knowledge_ids: ['kp-1'],
    } as ComposerConditions
    expect(canSave(withPreview(loadedA(), valid))).toBe(true)
  })

  it('refuses non-integer or negative counts', () => {
    const fractional = {
      ...conditionsA,
      counts: { ...conditionsA.counts, choice: 1.5 },
    } as unknown as ComposerConditions
    expect(canSave(withPreview(loadedA(), fractional))).toBe(false)

    const negative = {
      ...conditionsA,
      counts: { ...conditionsA.counts, proof: -1 },
    } as ComposerConditions
    expect(canSave(withPreview(loadedA(), negative))).toBe(false)
  })

  it('refuses a preview whose actual counts do not match its items', () => {
    const state = loadedA()
    state.preview = {
      ...previewA,
      counts: { ...countsA, choice: { ...countsA.choice, actual: 2 } },
    }
    expect(canSave(state)).toBe(false)
  })

  it('refuses non-continuous positions or duplicate item/snapshot/source ids', () => {
    const base = loadedA()

    const gap = { ...base, preview: { ...previewA, items: [{ ...previewA.items[0], position: 2 }] } }
    expect(canSave(gap)).toBe(false)

    const duplicateItem = {
      ...base,
      preview: {
        ...previewA,
        items: [previewA.items[0], { ...previewA.items[0], position: 2 }],
      },
    }
    expect(canSave(duplicateItem)).toBe(false)

    const duplicateSource = {
      ...base,
      preview: {
        ...previewA,
        items: [
          previewA.items[0],
          {
            ...previewA.items[0],
            id: '00000000-0000-0000-0000-000000000031',
            position: 2,
            snapshot_id: '00000000-0000-0000-0000-000000000032',
          },
        ],
      },
    }
    expect(canSave(duplicateSource)).toBe(false)
  })

  it('saves a partial preview whose shortfall matches the requested counts', () => {
    const conditionsC = {
      ...conditionsA,
      counts: { ...conditionsA.counts, choice: 2 },
    } as ComposerConditions
    const countsC = {
      ...countsA,
      choice: { requested: 2, available: 1, actual: 1, shortfall: 1 },
    }
    const partial = {
      ...previewA,
      id: '00000000-0000-0000-0000-000000000030',
      conditions: conditionsC,
      counts: countsC,
      preview_hash: 'c'.repeat(64),
      result_status: 'partial' as const,
    }
    const keyC = conditionKey(conditionsC)
    const state: ComposerState = {
      ...loadedA(),
      draft: conditionsC,
      draftConditionKey: keyC,
      preview: partial,
      previewConditionKey: keyC,
      resultStatus: 'partial',
      counts: countsC,
    }
    expect(canSave(state)).toBe(true)
  })

  it('ignores a same-seq success whose paper conditions disagree with the request', () => {
    const state = startB(loadedA())
    const mismatched = composerReducer(state, {
      type: 'generationSucceeded',
      seq: 2,
      conditionKey: keyB,
      result: { ...generationResultB, preview: previewA },
    })
    expect(mismatched).toEqual(state)
  })
})

describe('cross-operation races', () => {
  it('does not let a generation result replace a preview while saving', () => {
    let state = startSaveA(loadedA())
    state = composerReducer(state, {
      type: 'generationStarted',
      seq: 2,
      conditionKey: keyB,
      requestKey: requestKeyB,
    })
    state = composerReducer(state, {
      type: 'generationSucceeded',
      seq: 2,
      conditionKey: keyB,
      result: generationResultB,
    })
    expect(state.preview?.id).toBe(previewA.id)
    expect(state.save?.paperId).toBe(previewA.id)
  })

  it('ignores a late save result after a new preview is active', () => {
    let state = loadedA()
    state = composerReducer(state, { type: 'draftChanged', conditions: conditionsB })
    state = composerReducer(state, {
      type: 'generationStarted',
      seq: 2,
      conditionKey: keyB,
      requestKey: requestKeyB,
    })
    state = composerReducer(state, {
      type: 'generationSucceeded',
      seq: 2,
      conditionKey: keyB,
      result: generationResultB,
    })
    const late = composerReducer(state, {
      type: 'saveSucceeded',
      seq: 1,
      paperId: previewA.id,
      saved: savedA,
    })
    expect(late).toEqual(state)
  })

  it('does not let an old invalidated id poison the current preview', () => {
    let state = loadedA()
    state = composerReducer(state, { type: 'draftChanged', conditions: conditionsB })
    state = composerReducer(state, {
      type: 'generationStarted',
      seq: 2,
      conditionKey: keyB,
      requestKey: requestKeyB,
    })
    state = composerReducer(state, {
      type: 'generationSucceeded',
      seq: 2,
      conditionKey: keyB,
      result: generationResultB,
    })
    const unchanged = composerReducer(state, {
      type: 'previewInvalidated',
      paperId: previewA.id,
      error: '旧卷失效',
    })
    expect(unchanged).toEqual(state)
    expect(canSave(unchanged)).toBe(true)
  })
})

// Keep the event union exercised so a reducer contract change cannot silently
// drop an event type at compile time.
const _events: ComposerEvent[] = [
  { type: 'draftChanged', conditions: conditionsA },
  { type: 'generationStarted', seq: 1, conditionKey: keyA, requestKey: requestKeyA },
  {
    type: 'generationSucceeded',
    seq: 1,
    conditionKey: keyA,
    result: generationResultA,
  },
  { type: 'generationFailed', seq: 1, error: 'x' },
  {
    type: 'saveStarted',
    seq: 1,
    paperId: previewA.id,
    body: { title: 'x', preview_hash: previewA.preview_hash },
  },
  { type: 'saveSucceeded', seq: 1, paperId: previewA.id, saved: savedA },
  { type: 'saveFailed', seq: 1, paperId: previewA.id, error: 'x' },
  { type: 'previewRestored', conditionKey: keyA, paper: previewA },
  { type: 'previewInvalidated', paperId: previewA.id, error: 'x' },
]
void _events
