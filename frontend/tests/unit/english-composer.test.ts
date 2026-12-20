import { describe, expect, it } from 'vitest'

import { loadRecovery, storeRecovery } from '@/features/paper-composer/recovery'
import { copyConditions, isComposerConditions, isComposerOptions, isPaperView } from '@/features/paper-composer/validation'
import { composerOptions, conditionsA, ownerA, previewA, requestKeyA } from '../paper-composer-fixtures'

const english = { ...conditionsA, subject: 'english', grade: '高二' } as const
const physics = { ...conditionsA, subject: 'physics', grade: '高一' } as const

describe('上海高中英语与物理组卷', () => {
  it('keeps the selected ID and rejects duplicate IDs, count mismatches and substituted snapshots', () => {
    const item = previewA.items[0]
    const manual = { ...english, question_ids: [item.source_question_id] }
    expect(isComposerConditions(manual)).toBe(true)
    expect(copyConditions(manual)).toEqual(manual)
    expect(isComposerConditions({ ...manual, question_ids: [] })).toBe(false)
    expect(isComposerConditions({ ...manual, counts: { ...manual.counts, choice: 2 } })).toBe(false)
    expect(isComposerConditions({
      ...manual, question_ids: [item.source_question_id, item.source_question_id],
      counts: { ...manual.counts, choice: 2 },
    })).toBe(false)
    expect(isComposerConditions({ ...conditionsA, question_ids: manual.question_ids })).toBe(false)
    const chosen = { ...item, snapshot: { ...item.snapshot, subject: 'english' } }
    const preview = { ...previewA, conditions: manual, items: [chosen] }
    expect(isPaperView(preview)).toBe(true)
    expect(isPaperView({ ...preview, items: [{ ...chosen, source_question_id: requestKeyA }] })).toBe(false)
    expect(isPaperView({ ...preview, items: [item] })).toBe(false)
  })

  it('keeps grade and subject when recovering a pending request without changing old math requests', () => {
    for (const draft of [conditionsA, english, physics]) {
      const generation = { request_key: requestKeyA, conditions: draft }
      const pending = { version: 1, draft, generation, previewId: null, pendingSave: null } as const
      storeRecovery(sessionStorage, ownerA, pending)
      expect(loadRecovery(sessionStorage, ownerA)).toEqual(pending)
    }
  })

  it('validates Shanghai Physics options, conditions, and cross-subject snapshot isolation', () => {
    const physicsOptions = {
      ...composerOptions,
      subject: 'physics' as const,
      question_types: ['choice', 'fill_blank', 'subjective'] as const,
      difficulty_options: ['any'] as const,
      taxonomies: [],
    }
    expect(isComposerOptions(physicsOptions, 'physics')).toBe(true)
    expect(isComposerOptions(physicsOptions, 'english')).toBe(false)
    for (const grade of ['高一', '高二', '高三'] as const) {
      expect(isComposerConditions({ ...physics, grade })).toBe(true)
    }
    const item = previewA.items[0]
    const physicsItem = { ...item, snapshot: { ...item.snapshot, subject: 'physics' } }
    const englishItem = { ...item, snapshot: { ...item.snapshot, subject: 'english' } }
    expect(isPaperView({ ...previewA, conditions: physics, items: [physicsItem] })).toBe(true)
    // 物理试卷绝不接受英语或数学题面快照
    expect(isPaperView({ ...previewA, conditions: physics, items: [englishItem] })).toBe(false)
    expect(isPaperView({ ...previewA, conditions: physics, items: [item] })).toBe(false)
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
