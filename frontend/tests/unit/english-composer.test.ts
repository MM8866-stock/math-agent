import { describe, expect, it } from 'vitest'

import { loadRecovery, storeRecovery } from '@/features/paper-composer/recovery'
import { isComposerConditions, isComposerOptions } from '@/features/paper-composer/validation'
import { composerOptions, conditionsA, ownerA, requestKeyA } from '../paper-composer-fixtures'

const english = { ...conditionsA, subject: 'english', grade: '高二' } as const

describe('上海高中英语组卷', () => {
  it('keeps grade and subject when recovering a pending request without changing old math requests', () => {
    for (const draft of [conditionsA, english]) {
      const generation = { request_key: requestKeyA, conditions: draft }
      const pending = { version: 1, draft, generation, previewId: null, pendingSave: null } as const
      storeRecovery(sessionStorage, ownerA, pending)
      expect(loadRecovery(sessionStorage, ownerA)).toEqual(pending)
    }
  })

  it('validates the English options separately from the published math catalogue', () => {
    const options = {
      ...composerOptions,
      subject: 'english',
      question_types: ['choice', 'fill_blank', 'subjective'],
      difficulty_options: ['any'],
      taxonomies: [],
    }
    expect(isComposerOptions(options)).toBe(true)
    expect(isComposerOptions({ ...options, question_types: [...options.question_types, 'proof'] })).toBe(false)
    expect(isComposerOptions({ ...options, taxonomies: composerOptions.taxonomies })).toBe(false)
    expect(isComposerOptions(composerOptions)).toBe(true)
  })

  it('rejects mixed scopes and unsupported grades and preserves the three approved grades', () => {
    for (const grade of ['高一', '高二', '高三']) {
      expect(isComposerConditions({ ...english, grade })).toBe(true)
    }
    for (const delta of [
      { grade: '初一' }, { grade: null }, { subject: 'biology' }, { difficulty: 'estimated_easy' },
      { knowledge_mode: 'selected', taxonomy_version_id: requestKeyA, knowledge_ids: ['math'] },
      { counts: { ...english.counts, proof: 1 } },
    ]) expect(isComposerConditions({ ...english, ...delta })).toBe(false)
  })
})
