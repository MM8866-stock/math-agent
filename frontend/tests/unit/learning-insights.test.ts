import { expect, it } from 'vitest'
import type { GradeItem } from '@/lib/api/learningGrading'
import { gradingInsights } from '@/features/learning/gradeBreakdown'

const item: GradeItem = {
  key: null, number: '一、1', stem: '求解', kind: 'subjective', answer: 'x=4', reference: 'x=5',
  reference_source: 'paper', knowledge_source: 'model', full_score: 5, score: 3.8, status: 'partial',
  diagnosis: '漏解', advice: '验根', knowledge: ['方程', '方程', '代入'], page: 1, source: 'model',
  knowledge_ids: [], error_cause: null, pitfall_ids: [], pitfalls: [],
}

it('分题型统计，单题重复标签去重，多标签不重复增加总失分，知识点显示证据来源', () => {
  const result = gradingInsights([
    item,
    { ...item, kind: 'choice', status: 'correct', score: 5, knowledge_source: 'paper', knowledge: ['方程'] },
    { ...item, status: 'blank', score: 0, answer: null, knowledge: ['代入'] },
    { ...item, kind: 'unknown', status: 'incorrect', score: 0, knowledge_source: 'none', knowledge: [] },
  ])
  expect(result).toEqual({
    lost: 11.2, missed: 3, missingKnowledge: 1, lostIndexes: new Set([0, 2, 3]),
    topics: [
      { name: '代入', missed: 2, count: 2, indexes: [0, 2], source: 'model', lost: 6.2 },
      { name: '方程', missed: 1, count: 2, indexes: [0], source: 'mixed', lost: 1.2 },
    ],
    byKind: [
      { kind: 'subjective', count: 2, score: 3.8, full: 10, rate: 38, lost: 6.2 },
      { kind: 'choice', count: 1, score: 5, full: 5, rate: 100, lost: 0 },
      { kind: 'unknown', count: 1, score: 0, full: 5, rate: 0, lost: 5 },
    ],
  })
})

it('未评分题不算失分，满分卷没有待订正知识点', () => {
  const report = gradingInsights([
    { ...item, score: null, status: 'uncertain', source: 'review' },
    { ...item, score: 5, status: 'correct' },
  ])
  expect(report).toMatchObject({ lost: 0, missed: 0, lostIndexes: new Set(), topics: [], byKind: [{ rate: 100, count: 1 }] })
})
