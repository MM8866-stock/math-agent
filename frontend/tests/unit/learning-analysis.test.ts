import { describe, expect, it } from 'vitest'

import { examTotal, reportSummary, scoreRate, summarize, trend } from '@/features/learning/analysis'
import { exampleProfile } from '@/features/learning/demo'
import { formatScore } from '@/features/learning/formatters'
import type { Exam, Score } from '@/lib/api/learning'

const profile = exampleProfile(new Date(2026, 11, 19))
const series = '综合考试'
const subject = (name: string, score: number | null, full = 100): Score => ({
  subject: name, score, full_score: full, class_rank: null, grade_rank: null, class_average: null,
})
const math = (score: number | null, full?: number) => subject('数学', score, full)
const exam = (date: string, scores: Score[], category = series): Exam => ({
  ...profile.exams[0], name: date, id: date, exam_date: date, scores, category,
})

describe('学情统计口径', () => {
  it('零分是有效成绩，缺考不计零、不显示不完整的总分或虚假的进退', () => {
    const first = exam('2026-09-01', [math(0)])
    const mid = exam('2026-10-01', [math(null), subject('物理', 72)])
    expect(examTotal(first)).toEqual({ score: 0, full: 100, rate: 0, missing: 0 })
    expect(examTotal(mid)).toEqual({ score: null, full: 200, rate: null, missing: 1 })
    const summary = summarize({ ...profile, exams: [first, mid] })
    expect(summary.latest).toBe(mid)
    expect(summary.previous).toBeNull()
    expect(summary.focus[0]).toContain('未出分')
    expect(trend([first, mid], '数学', series).map(p => p.rate)).toEqual([0, null])
  })

  it('只比较同类别同科目组合，保留同组断点，跳过全缺考场次选取总览和趋势基准', () => {
    const first = exam('2026-09-01', [math(80), subject('物理', 60)])
    const other = exam('2026-09-30', [math(80)], '单元测验')
    const absent = exam('2026-10-01', [math(null), subject('物理', null)])
    const latest = exam('2026-11-01', [subject('物理', 70), math(110, 125)])
    const waiting = exam('2026-11-30', [math(null)])
    const exams = [waiting, first, other, absent, latest]
    const summary = summarize({ ...profile, exams })
    expect(summary.latest).toBe(latest)
    expect(summary.previous).toBe(first)
    expect(trend(exams, '', series).map(p => p.rate)).toEqual([70, null, 80])
    expect(trend(exams, '数学', series).map(p => p.rate)).toEqual([80, null, 88, null])
    expect(trend(exams, '物理', series).map(p => p.classRank)).toEqual([null, null, null])
    expect(trend(exams, '', '未录入')).toEqual([])
    expect(exams[1]).toBe(first)
  })

  it('小数按录入精度求和，恰好达标不误报，差值不足 0.1 时明确提示', () => {
    expect(formatScore(102.25)).toBe('102.25')
    expect(scoreRate(58, 100)).toBe(58)
    expect(examTotal(exam('2026-10-01', [math(0.1), subject('英语', 0.2)])).score).toBe(0.3)
    const sample = { ...profile, tasks: [], student: { ...profile.student, target_rate: 58 } }
    const achieved = summarize({ ...sample, exams: [exam('2026-11-01', [math(58)])] })
    expect(achieved.focus).toEqual([])
    expect(achieved.praise[0]).toContain('已达到')
    const close = summarize({ ...sample, exams: [exam('2026-11-01', [math(57.99)])] })
    expect(close.focus[0]).toContain('不足 0.1')
  })

  it('回看旧考试只采用当时的记录，不把后续成绩或任务带入历史结论', () => {
    const [latest, selected, prior] = profile.exams
    const report = reportSummary(profile.student, selected, profile.exams)
    expect(report.exams).toEqual([selected, prior])
    expect(report.previous).toBe(prior)
    expect(report.focus.join('')).not.toContain('已过截止日期')
    expect(report.praise.join('')).not.toContain(latest.name)
    const absent = exam('2026-12-25', [math(null)])
    const waiting = reportSummary(profile.student, absent, [absent, ...profile.exams])
    expect(waiting.previous).toBeNull()
    expect(waiting.praise).toEqual([])
    expect(waiting.focus[0]).toContain('尚无有效成绩')
  })

  it('按本地日历判断逾期，将完成与复查分开，复查正确率按题量汇总', () => {
    const summary = summarize(profile, '2026-12-19')
    expect(summary.pending).toHaveLength(2)
    expect(summary.overdue).toHaveLength(1)
    expect(summarize(profile, '2026-12-16').overdue).toHaveLength(0)
    expect(summary.awaiting).toHaveLength(1)
    expect(summary.verifiedCount).toBe(2)
    expect([summary.reviewCorrect, summary.reviewTotal]).toEqual([6, 7])
    expect(examTotal(profile.exams[0]).score).toBe(488)
  })

  it('无成绩、无任务时不产生结论', () => {
    const summary = summarize({ ...profile, exams: [], tasks: [] })
    expect(summary).toMatchObject({ latest: null, previous: null, focus: [], praise: [], subjects: [] })
  })
})
