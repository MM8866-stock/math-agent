import type { GradeItem } from '@/lib/api/learningGrading'

interface Topic {
  name: string
  count: number
  missed: number
  lost: number
  indexes: number[]
  source: 'paper' | 'model' | 'mixed'
}

/** 只汇总已评分题。以百分之一分累计，整卷失分按题去重，知识点只描述关联。 */
export function gradingInsights(items: GradeItem[]) {
  const kinds = new Map<GradeItem['kind'], { count: number; score: number; full: number }>()
  const groups = new Map<string, Topic>()
  let missingKnowledge = 0
  let lost = 0
  const lostIndexes = new Set<number>()

  items.forEach((item, index) => {
    if (item.score === null || item.full_score === null || item.status === 'uncertain' || item.source === 'review') return
    const score = Math.round(item.score * 100)
    const full = Math.round(item.full_score * 100)
    const gap = full - score
    const kind = kinds.get(item.kind) ?? { count: 0, score: 0, full: 0 }
    kind.count += 1
    kind.score += score
    kind.full += full
    kinds.set(item.kind, kind)

    const names = new Set(item.knowledge.map(name => name.trim()).filter(Boolean))
    if (gap > 0) {
      lostIndexes.add(index)
      lost += gap
      if (!names.size || item.knowledge_source === 'none') missingKnowledge += 1
    }
    if (item.knowledge_source === 'none') return
    for (const name of names) {
      const group: Topic = groups.get(name) ?? {
        name, count: 0, missed: 0, lost: 0, indexes: [], source: item.knowledge_source,
      }
      if (group.source !== item.knowledge_source) group.source = 'mixed'
      group.count += 1
      if (gap > 0) {
        group.missed += 1
        group.lost += gap
        group.indexes.push(index)
      }
      groups.set(name, group)
    }
  })

  const topics = Array.from(groups.values())
    .filter(group => group.missed)
    .sort((a, b) => b.lost - a.lost || b.missed - a.missed || a.indexes[0] - b.indexes[0])
    .map(group => ({ ...group, lost: group.lost / 100 }))
  const byKind = Array.from(kinds, ([kind, { count, score, full }]) => ({
    kind, count, score: score / 100, full: full / 100, rate: score * 100 / full, lost: (full - score) / 100,
  }))
  return { byKind, topics, missingKnowledge, lost: lost / 100, lostIndexes, missed: lostIndexes.size }
}
