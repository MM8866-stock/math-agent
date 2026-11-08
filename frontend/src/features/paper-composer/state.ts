// 模块职责：组卷草稿、预览和保存的竞态隔离，不执行网络或存储操作。

import type { ComposerConditions, ComposerEvent, ComposerState, GenerationOperation } from './types'
import {
  copyConditions,
  copySaveInput,
  isComposerConditions,
  isFreshPreview,
  isGenerationResult,
  isPaperView,
  isSaveInput,
  isUuid,
  sameCountRows,
} from './validation'

export type { ComposerEvent, ComposerState } from './types'

export function conditionKey(conditions: ComposerConditions): string {
  return JSON.stringify({
    knowledge_mode: conditions.knowledge_mode,
    taxonomy_version_id: conditions.taxonomy_version_id?.toLowerCase() ?? null,
    knowledge_ids: [...new Set(conditions.knowledge_ids)].sort(),
    difficulty: conditions.difficulty,
    counts: {
      choice: conditions.counts.choice,
      fill_blank: conditions.counts.fill_blank,
      subjective: conditions.counts.subjective,
      proof: conditions.counts.proof,
    },
  })
}

export function initialComposerState(): ComposerState {
  const draft: ComposerConditions = {
    knowledge_mode: 'all',
    taxonomy_version_id: null,
    knowledge_ids: [],
    difficulty: 'any',
    counts: { choice: 5, fill_blank: 5, subjective: 2, proof: 0 },
  }
  return {
    draft,
    draftConditionKey: conditionKey(draft),
    requestSeq: 0,
    generation: null,
    lastGeneration: null,
    preview: null,
    previewConditionKey: null,
    resultStatus: null,
    counts: null,
    saveSeq: 0,
    save: null,
    invalidPreviewId: null,
    error: null,
  }
}

function conditionsFor(operation: GenerationOperation): ComposerConditions | null {
  try {
    // 条件键由本模块生成，保留发起时的条件；草稿后续修改不能改变响应的计数依据。
    const value: unknown = JSON.parse(operation.conditionKey)
    return isComposerConditions(value) ? value : null
  } catch {
    return null
  }
}

function nextSequence(seq: number, previous: number): boolean {
  return Number.isSafeInteger(seq) && seq > previous
}

export function canSave(state: ComposerState): boolean {
  const paper = state.preview
  return state.generation === null
    && state.save === null
    && isComposerConditions(state.draft)
    && state.draftConditionKey === conditionKey(state.draft)
    && isPaperView(paper)
    && paper.state === 'preview'
    && isFreshPreview(paper)
    && state.resultStatus === paper.result_status
    && state.counts !== null
    && sameCountRows(state.counts, paper.counts)
    && state.invalidPreviewId !== paper.id
    && state.previewConditionKey === conditionKey(paper.conditions)
    && state.previewConditionKey === state.draftConditionKey
}

export function composerReducer(state: ComposerState, event: ComposerEvent): ComposerState {
  switch (event.type) {
    case 'draftChanged': {
      const draft = copyConditions(event.conditions)
      return { ...state, draft, draftConditionKey: conditionKey(draft), error: null }
    }
    case 'generationStarted': {
      if (state.save !== null
        || !nextSequence(event.seq, state.requestSeq)
        || !isComposerConditions(state.draft)
        || event.conditionKey !== state.draftConditionKey
        || event.conditionKey !== conditionKey(state.draft)
        || !isUuid(event.requestKey)) return state
      const operation: GenerationOperation = {
        seq: event.seq,
        conditionKey: event.conditionKey,
        requestKey: event.requestKey,
      }
      return {
        ...state,
        requestSeq: event.seq,
        generation: operation,
        lastGeneration: operation,
        error: null,
      }
    }
    case 'generationSucceeded': {
      const operation = state.generation
      if (state.save !== null
        || operation === null
        || event.seq !== operation.seq
        || event.conditionKey !== operation.conditionKey) return state
      const conditions = conditionsFor(operation)
      if (conditions === null || !isGenerationResult(event.result, conditions)) return state
      const paper = event.result.preview
      if (paper !== null && conditionKey(paper.conditions) !== operation.conditionKey) return state
      return {
        ...state,
        generation: null,
        preview: paper,
        previewConditionKey: paper === null ? null : operation.conditionKey,
        resultStatus: event.result.result_status,
        counts: event.result.counts,
        invalidPreviewId: null,
        error: null,
      }
    }
    case 'generationFailed': {
      if (state.generation === null || event.seq !== state.generation.seq) return state
      return { ...state, generation: null, error: event.error }
    }
    case 'saveStarted': {
      const paper = state.preview
      if (!canSave(state)
        || paper === null
        || !nextSequence(event.seq, state.saveSeq)
        || event.paperId !== paper.id
        || !isSaveInput(event.body)
        || event.body.preview_hash !== paper.preview_hash) return state
      return {
        ...state,
        saveSeq: event.seq,
        save: { seq: event.seq, paperId: event.paperId, body: copySaveInput(event.body) },
        error: null,
      }
    }
    case 'saveSucceeded': {
      const operation = state.save
      const current = state.preview
      if (operation === null
        || current === null
        || operation.seq !== event.seq
        || operation.paperId !== event.paperId
        || current.id !== event.paperId
        || !isPaperView(event.saved)
        || event.saved.state !== 'saved'
        || event.saved.id !== event.paperId
        || event.saved.preview_hash !== operation.body.preview_hash
        || event.saved.title !== operation.body.title
        || conditionKey(event.saved.conditions) !== state.previewConditionKey
        || !sameCountRows(event.saved.counts, current.counts)) return state
      return {
        ...state,
        save: null,
        preview: event.saved,
        resultStatus: event.saved.result_status,
        counts: event.saved.counts,
        error: null,
      }
    }
    case 'saveFailed': {
      if (state.save === null
        || state.preview?.id !== event.paperId
        || state.save.seq !== event.seq
        || state.save.paperId !== event.paperId) return state
      return { ...state, save: null, error: event.error }
    }
    case 'previewRestored': {
      if (state.generation !== null
        || state.save !== null
        || !isPaperView(event.paper)
        || event.conditionKey !== conditionKey(event.paper.conditions)) return state
      const draft = copyConditions(event.paper.conditions)
      return {
        ...state,
        draft,
        draftConditionKey: event.conditionKey,
        preview: event.paper,
        previewConditionKey: event.conditionKey,
        resultStatus: event.paper.result_status,
        counts: event.paper.counts,
        invalidPreviewId: null,
        error: null,
      }
    }
    case 'previewInvalidated': {
      if (state.preview?.id !== event.paperId) return state
      return { ...state, invalidPreviewId: event.paperId, error: event.error }
    }
  }
}
