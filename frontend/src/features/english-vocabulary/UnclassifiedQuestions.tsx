'use client'

import Link from 'next/link'
import { useEffect, useState } from 'react'

import { Pagination } from '@/components/Pagination'
import { getScope, getUnclassifiedQuestions, type RankingScope, type UnclassifiedQuestions as Result } from '@/lib/api/englishVocabulary'
import { englishQuestionKindLabel } from '@/lib/subjects'

const field = 'h-9 rounded-lg border border-slate-200 bg-white px-3 text-sm'

export function UnclassifiedQuestions() {
  const [filters, setFilters] = useState<RankingScope & { page: number; page_size: number }>({ year_from: '', year_to: '', english_question_kind: '', page: 1, page_size: 20 })
  const [years, setYears] = useState<number[]>([])
  const [result, setResult] = useState<Result>()
  const [error, setError] = useState(false)
  const [loading, setLoading] = useState(true)
  const invalidYears = Boolean(filters.year_from && filters.year_to && Number(filters.year_from) > Number(filters.year_to))

  useEffect(() => {
    if (invalidYears) return
    const controller = new AbortController()
    const scope = { year_from: filters.year_from, year_to: filters.year_to, english_question_kind: filters.english_question_kind }
    getScope(scope, controller.signal).then(({ data }) => { if (!controller.signal.aborted) setYears(data.years) }).catch(() => {})
    return () => controller.abort()
  }, [filters.year_from, filters.year_to, filters.english_question_kind, invalidYears])

  useEffect(() => {
    if (invalidYears) return
    const controller = new AbortController()
    getUnclassifiedQuestions(filters, controller.signal).then(({ data }) => { if (!controller.signal.aborted) { setResult(data); setError(false); setLoading(false) } }).catch(() => { if (!controller.signal.aborted) { setError(true); setLoading(false) } })
    return () => controller.abort()
  }, [filters, invalidYears])

  function update(change: Partial<typeof filters>) {
    setError(false)
    setResult(undefined)
    setLoading(true)
    setFilters(value => ({ ...value, page: 1, ...change }))
  }

  return <section className="space-y-4">
    <p className="text-sm leading-6 text-slate-600">仅列出题面存在未分类片段的英语题。点击进入题目编辑并保存后，后台会自动重新分词归类。</p>
    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap gap-2" aria-label="未分类题型筛选">
        <button type="button" className={filters.english_question_kind ? field : field + ' border-blue-500 bg-blue-50 text-blue-700'} onClick={() => update({ english_question_kind: '' })}>全部 · {Object.values(result?.by_kind ?? {}).reduce((a, b) => a + b, 0)}</button>
        {Object.entries(result?.by_kind ?? {}).map(([kind, count]) => <button type="button" key={kind} className={filters.english_question_kind === kind ? field + ' border-blue-500 bg-blue-50 text-blue-700' : field} onClick={() => update({ english_question_kind: kind })}>{englishQuestionKindLabel(kind) || kind} · {count}</button>)}
      </div>
      <select aria-label="起始年份" className={field} value={filters.year_from} onChange={e => update({ year_from: e.target.value })}><option value="">起始年份</option>{years.map(y => <option key={y}>{y}</option>)}</select>
      <span className="text-slate-400">至</span>
      <select aria-label="结束年份" className={field} value={filters.year_to} onChange={e => update({ year_to: e.target.value })}><option value="">结束年份</option>{years.map(y => <option key={y}>{y}</option>)}</select>
      <select aria-label="每页条数" className={field} value={filters.page_size} onChange={e => update({ page_size: Number(e.target.value) })}><option value={20}>20 条</option><option value={50}>50 条</option><option value={100}>100 条</option></select>
    </div>
    {invalidYears ? <p role="alert">起始年份不能晚于结束年份。</p>
      : error ? <p role="alert">异常题加载失败。<button type="button" className="ml-2 text-blue-700 hover:underline" onClick={() => update({})}>重新加载</button></p>
      : loading ? <p role="status" className="py-8 text-center text-slate-500">正在加载异常题…</p>
      : result && !result.total ? <p className="py-8 text-center text-slate-500">当前筛选条件下没有未分类题。</p>
      : result && result.items.length > 0 && <>
      <div className="space-y-3">
        {result.items.map(item => <article key={item.question_id} className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex flex-wrap items-center gap-2 text-sm text-slate-500"><strong className="text-slate-900">#{item.question_number}</strong><span className="rounded bg-amber-50 px-2 py-1 text-amber-700">{englishQuestionKindLabel(item.english_question_kind) || item.english_question_kind || '未标注题型'}</span><Link className="ml-auto text-blue-700 hover:underline" href={'/questions/' + item.question_id}>查看题目</Link></div>
          <p className="mt-3 whitespace-pre-wrap break-words font-serif leading-7 text-slate-800">{item.stem_preview}</p>
          <div className="mt-3 space-y-1 text-sm text-slate-500">{item.sources.map(source => <Link key={source.paper_id + ':' + source.source_order} className="block hover:text-blue-700 hover:underline" href={`/questions/${item.question_id}?fromPaper=${source.paper_id}&sourceOrder=${source.source_order}`}>{[source.exam_year, source.region, source.exam_type, source.paper_title, source.question_no ? '题号 ' + source.question_no : '卷内顺序 ' + source.source_order].filter(Boolean).join(' · ')}</Link>)}{!item.sources.length && '暂无关联试卷'}</div>
        </article>)}
      </div>
      <Pagination page={result.page} pageSize={result.page_size} total={result.total} onPageChange={page => update({ page })} />
    </>}
  </section>
}
