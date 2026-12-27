// 模块职责：组卷草稿、预览和保存的竞态隔离，不执行网络或存储操作。

import type { ComposerConditions, ComposerEvent, ComposerState, GenerationOperation, PaperView, PendingSave } from './types'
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
  const base = {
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
  }
  const hasQuestionIds = conditions.question_ids !== undefined && conditions.question_ids !== null
  const hasExcludeStudent = conditions.exclude_student_id !== undefined && conditions.exclude_student_id !== null
  const isLegacyMath = (conditions.subject === undefined || conditions.subject === 'math')
    && (conditions.grade === undefined || conditions.grade === null)
    && !hasQuestionIds
    && !hasExcludeStudent
  if (isLegacyMath) return JSON.stringify(base)
  return JSON.stringify({
    subject: conditions.subject ?? 'math',
    grade: conditions.grade ?? null,
    ...base,
    ...(hasExcludeStudent ? { exclude_student_id: conditions.exclude_student_id?.toLowerCase() } : {}),
    ...(hasQuestionIds
      ? {
          question_ids: Array.isArray(conditions.question_ids)
            ? conditions.question_ids.map((id) => (typeof id === 'string' ? id.toLowerCase() : id))
            : conditions.question_ids,
        }
      : {}),
  })
}

export function conditionsFromKey(key: string | null): ComposerConditions | null {
  if (key === null) return null
  try {
    const value: unknown = JSON.parse(key)
    return isComposerConditions(value) ? value : null
  } catch {
    return null
  }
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
    resultConditionKey: null,
    resultStatus: null,
    counts: null,
    saveSeq: 0,
    save: null,
    pendingSave: null,
    invalidPreviewId: null,
    error: null,
  }
}

function conditionsFor(operation: GenerationOperation): ComposerConditions | null {
  // 条件键由本模块生成，保留发起时的条件；草稿后续修改不能改变响应的计数依据。
  return conditionsFromKey(operation.conditionKey)
}

function nextSequence(seq: number, previous: number): boolean {
  return Number.isSafeInteger(seq) && seq > previous
}

function saveContextValid(state: ComposerState): boolean {
  const paper = state.preview
  return state.generation === null
    && state.save === null
    && isComposerConditions(state.draft)
    && state.draftConditionKey === conditionKey(state.draft)
    && isPaperView(paper)
    && paper.state === 'preview'
    && state.resultStatus === paper.result_status
    && state.counts !== null
    && sameCountRows(state.counts, paper.counts)
    && state.invalidPreviewId !== paper.id
    && state.previewConditionKey === conditionKey(paper.conditions)
    && state.previewConditionKey === state.draftConditionKey
}

function matchesPendingSave(value: PendingSave | null, paper: PaperView): value is PendingSave {
  return value !== null
    && isUuid(value.paperId)
    && value.paperId === paper.id
    && isSaveInput(value.body)
    && value.body.preview_hash === paper.preview_hash
}

export function canSave(state: ComposerState): boolean {
  return saveContextValid(state) && state.preview !== null && isFreshPreview(state.preview)
}

export function composerReducer(state: ComposerState, event: ComposerEvent): ComposerState {
  switch (event.type) {
    case 'draftChanged': {
      const draft = copyConditions(event.conditions)
      return { ...state, draft, draftConditionKey: conditionKey(draft), error: null }
    }
    case 'subjectChanged': {
      if (state.generation !== null || state.save !== null || state.pendingSave !== null) return state
      const draft = copyConditions(event.conditions)
      return {
        ...state,
        draft,
        draftConditionKey: conditionKey(draft),
        preview: null,
        previewConditionKey: null,
        resultConditionKey: null,
        resultStatus: null,
        counts: null,
        invalidPreviewId: null,
        error: null,
      }
    }
    case 'generationStarted': {
      if (state.save !== null
        || state.pendingSave !== null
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
        resultConditionKey: operation.conditionKey,
        resultStatus: event.result.result_status,
        counts: event.result.counts,
        pendingSave: null,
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
        || state.pendingSave !== null
        || paper === null
        || !nextSequence(event.seq, state.saveSeq)
        || event.paperId !== paper.id
        || !isSaveInput(event.body)
        || event.body.preview_hash !== paper.preview_hash) return state
      const pendingSave: PendingSave = { paperId: event.paperId, body: copySaveInput(event.body) }
      return {
        ...state,
        saveSeq: event.seq,
        save: { ...pendingSave, seq: event.seq },
        pendingSave,
        error: null,
      }
    }
    case 'saveRetryStarted': {
      const paper = state.preview
      const pendingSave = state.pendingSave
      if (!saveContextValid(state)
        || paper === null
        || !matchesPendingSave(pendingSave, paper)
        || !nextSequence(event.seq, state.saveSeq)
        || event.paperId !== pendingSave.paperId
        || !isSaveInput(event.body)
        || event.body.preview_hash !== pendingSave.body.preview_hash
        || copySaveInput(event.body).title !== pendingSave.body.title) return state
      // 仅重放已发出的原 ID、标题和签名；期限不否定后端可能已经提交的保存。
      return {
        ...state,
        saveSeq: event.seq,
        save: { seq: event.seq, paperId: pendingSave.paperId, body: copySaveInput(pendingSave.body) },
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
        pendingSave: null,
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
      const witness = event.pendingSave ?? null
      const pendingSave = event.paper.state === 'preview' && matchesPendingSave(witness, event.paper)
        ? { paperId: witness.paperId, body: copySaveInput(witness.body) }
        : null
      return {
        ...state,
        draft,
        draftConditionKey: event.conditionKey,
        preview: event.paper,
        previewConditionKey: event.conditionKey,
        resultConditionKey: event.conditionKey,
        resultStatus: event.paper.result_status,
        counts: event.paper.counts,
        pendingSave,
        invalidPreviewId: null,
        error: null,
      }
    }
    case 'previewInvalidated': {
      if (state.preview?.id !== event.paperId) return state
      return { ...state, pendingSave: null, invalidPreviewId: event.paperId, error: event.error }
    }
  }
}
