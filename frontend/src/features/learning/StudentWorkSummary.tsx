// 模块职责：学情总览上方的学生端统计卡片，与学生“我的分析”同一份数字，只计已发布给学生的上传。

'use client'

import { BarChart3 } from 'lucide-react'
import { useEffect, useState } from 'react'

import { studentSummary, type LearningSummary, type SummaryRange } from '@/lib/api/learningGrading'

import { ERROR_CAUSES, ERROR_CAUSE_LABEL, gradingErrorMessage } from './GradingTypes'

const RANGES: [SummaryRange, string][] = [['30d', '近 30 天'], ['90d', '近 90 天'], ['all', '全部']]

export function StudentWorkSummary({ studentId }: { studentId: string }) {
  const [range, setRange] = useState<SummaryRange>('30d')
  const [state, setState] = useState<{ data?: LearningSummary, error?: string }>({})

  useEffect(() => {
    const controller = new AbortController()
    studentSummary(studentId, range, controller.signal)
      .then(data => setState({ data }))
      .catch(error => {
        if (!controller.signal.aborted) setState({ error: gradingErrorMessage(error, '学生端统计加载失败，请刷新重试。') })
      })
    return () => controller.abort()
  }, [studentId, range])

  const { data, error } = state
  const causes = data ? [
    ...ERROR_CAUSES.map(cause => [ERROR_CAUSE_LABEL[cause], data.causes[cause] ?? 0] as const),
    ['未作答', data.blank] as const,
    ['未分类', data.causes.unclassified ?? 0] as const,
  ].filter(([, count]) => count > 0) : []

  return (
    <section aria-label="学生端统计" className="mb-6 rounded-2xl border border-[#e5ded4] bg-white p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="flex items-center gap-2 text-sm font-bold">
          <BarChart3 size={16} aria-hidden />学生端作业统计（已发布的结果）
        </h2>
        <div className="flex gap-1" role="group" aria-label="时间范围">
          {RANGES.map(([value, label]) => (
            <button key={value} type="button" aria-pressed={range === value} onClick={() => setRange(value)}
              className={`rounded-lg border px-3 py-1 text-xs font-semibold ${range === value
                ? 'border-slate-900 bg-slate-900 text-white' : 'border-[#e2dbd0] bg-white'}`}>
              {label}
            </button>
          ))}
        </div>
      </div>
      {error ? <p className="mt-3 text-sm text-red-700" role="alert">{error}</p>
        : !data ? <p className="mt-3 text-sm text-slate-500" role="status">正在加载…</p>
        : !data.judged ? <p className="mt-3 text-sm text-slate-500">这段时间还没有发布给学生的批改结果。</p>
        : (
          <div className="mt-4 grid gap-5 md:grid-cols-3">
            <div>
              <p className="text-2xl font-bold">{Math.round((data.correct / data.judged) * 100)}%</p>
              <p className="text-xs text-slate-500">全对率 · {data.works} 份 · {data.judged} 道题</p>
              <p className="mt-1 text-xs text-slate-500">
                全对 {data.correct} · 部分对 {data.partial} · 错 {data.incorrect} · 未作答 {data.blank}
              </p>
            </div>
            <div>
              <p className="mb-2 text-xs font-semibold text-slate-500">错因分布</p>
              {causes.length ? (
                <ul className="space-y-1 text-sm">
                  {causes.map(([label, count]) => <li key={label} className="flex justify-between"><span>{label}</span><span>{count} 道</span></li>)}
                </ul>
              ) : <p className="text-sm text-slate-500">没有错题。</p>}
            </div>
            <div>
              <p className="mb-2 text-xs font-semibold text-slate-500">薄弱知识点</p>
              {data.weak.length ? (
                <ol className="space-y-1 text-sm">
                  {data.weak.map(point => (
                    <li key={point.id} className="flex justify-between gap-2">
                      <span>{point.name}<span className="ml-1 text-xs text-slate-500">{point.chapter.name}</span></span>
                      <span className="shrink-0">错 {point.wrong} / {point.total}</span>
                    </li>
                  ))}
                </ol>
              ) : <p className="text-sm text-slate-500">暂无可统计的知识点。</p>}
            </div>
          </div>
        )}
    </section>
  )
}
