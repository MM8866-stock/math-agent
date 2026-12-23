import { expect, it } from 'vitest'

import { buildGradeEdits, createRunDrafts, summarizeGradingItems } from '@/features/learning/GradingTypes'
import type { GradeItem } from '@/lib/api/learningGrading'

const item: GradeItem = {
  number: '1', key: 'question', stem: '计算 7+5', kind: 'fill_blank', answer: '13', reference: '12',
  score: 0, full_score: 4, status: 'incorrect', source: 'rule', diagnosis: '加法算错', advice: '凑十',
  knowledge: ['加法'], page: 1, reference_source: 'paper', knowledge_source: 'model',
  knowledge_ids: [], error_cause: 'calculation', pitfall_ids: [], pitfalls: [],
}

it('整卷统计区分零分与漏识别，未评分时不可写入成绩', () => {
  const missing: GradeItem = { ...item, answer: null, status: 'uncertain', source: 'review', score: null }
  expect(summarizeGradingItems([item, missing])).toMatchObject({
    totalFull: 8, missingScore: 1, rate: null, uncertain: 1, incorrect: 1, canConfirmServerState: false,
  })
  expect(summarizeGradingItems([item])).toMatchObject({ rate: 0, canConfirmServerState: true })
})

it('只提交改动题目，人工给零分保留，超出满分拒绝', () => {
  const items = [item, { ...item, key: 'q2', number: '2' }]
  const original = createRunDrafts(items)
  const edits = createRunDrafts(items)
  edits[1].manualScore = '0'
  expect(buildGradeEdits(items, edits, original)).toEqual({
    ok: true, edits: [{ index: 1, answer: '13', manual_score: 0, full_score: 4, note: null, error_cause: 'calculation' }],
  })
  edits[1].errorCause = ''
  expect(buildGradeEdits(items, edits, original)).toMatchObject({
    ok: false, count: 1, errors: { 1: { errorCause: '判为错或部分对时请选择错因' } },
  })
  edits[1].manualScore = '4'
  expect(buildGradeEdits(items, edits, original)).toMatchObject({ ok: true, edits: [{ index: 1, manual_score: 4, error_cause: null }] })
  edits[1].manualScore = '4.01'
  expect(buildGradeEdits(items, edits, original)).toMatchObject({ ok: false, count: 1 })
})

it('撤销人工分时不把旧诊断作为新备注提交', () => {
  const marked: GradeItem = { ...item, source: 'manual', diagnosis: '核对后给零分' }
  const base = createRunDrafts([marked])
  const revised = [{ ...base[0], manualScore: '' }]
  expect(buildGradeEdits([marked], revised, base)).toEqual({
    ok: true, edits: [{ index: 0, answer: '13', full_score: 4, manual_score: null, note: null, error_cause: 'calculation' }],
  })
})
