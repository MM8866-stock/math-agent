'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Pagination } from '@/components/Pagination'
import { listReviewPapers, type PaperReviewFilter, type ReviewPaperDto } from '@/lib/api/paper-reviews'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'
import { PaperReviewDetail } from './PaperReviewDetail'
import { paperReviewLabel } from './paperReviewModel'

export function PaperReviewCenter({ initialPaperId }: { initialPaperId?: string | null }) {
  return initialPaperId ? <PaperReviewDetail key={initialPaperId} paperId={initialPaperId} /> : <PaperReviewList />
}

function PaperReviewList() {
  const [status, setStatus] = useState<PaperReviewFilter>('actionable')
  const [page, setPage] = useState(1)
  const [data, setData] = useState<{ items: ReviewPaperDto[]; total: number; page_size: number }>({ items: [], total: 0, page_size: 20 })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const controller = useRef<AbortController | null>(null)

  const load = useCallback(async (filter: PaperReviewFilter, nextPage: number, silent = false) => {
    controller.current?.abort()
    const active = new AbortController()
    controller.current = active
    if (!silent) setLoading(true)
    try {
      const result = await listReviewPapers({ status: filter, page: nextPage }, active.signal)
      if (active.signal.aborted) return false
      if (result.items.length === 0 && result.total > 0 && nextPage > 1) {
        setPage(Math.ceil(result.total / result.page_size))
        return true
      }
      setData(result)
      setError(null)
      return true
    } catch (cause) {
      if (!active.signal.aborted) setError(toErrorView(cause).message)
      return false
    } finally {
      if (!active.signal.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const timer = window.setTimeout(() => void load(status, page), 0)
    return () => { window.clearTimeout(timer); controller.current?.abort() }
  }, [load, page, status])
  usePolling(data.items.some((paper) => paper.regenerating_count > 0) && !loading, () => load(status, page, true), { intervalMs: 5000 })

  return <main className="mx-auto w-full max-w-6xl space-y-5 p-4 sm:p-6 lg:p-8">
    <header className="flex flex-wrap items-start justify-between gap-4">
      <div>
        <span className="text-xs font-semibold tracking-wider text-indigo-700">按卷审核</span>
        <h1 className="mt-1 text-3xl font-bold tracking-tight text-slate-950">审核中心</h1>
        <p className="mt-2 text-sm text-slate-600">全部题目审核通过后会自动登记到试卷库，无需再次确认。拒绝题可单独按建议重新生成，新结果仍需人工复审。</p>
      </div>
      <button type="button" disabled={loading} onClick={() => void load(status, page)} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:opacity-50">刷新试卷</button>
    </header>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <label className="flex items-center gap-2 text-sm font-medium">试卷状态
        <select value={status} disabled={loading} onChange={(event) => { setStatus(event.target.value as PaperReviewFilter); setPage(1) }} className="rounded-lg border border-slate-300 bg-white px-3 py-2">
          <option value="actionable">待处理</option><option value="all">全部试卷</option><option value="completed">已完成</option>
        </select>
      </label>
      <span className="text-sm text-slate-500">共 {data.total} 份试卷</span>
    </div>
    {error ? <p role="alert" className="rounded-xl bg-red-50 p-4 text-sm text-red-800">{error}</p> : null}
    {loading ? <p role="status" className="py-6 text-center text-sm text-slate-500">正在加载试卷…</p> : null}
    {!loading && !error && !data.items.length ? <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-12 text-center text-slate-600">当前没有符合条件的试卷，可切换到全部试卷查看历史结果。</div> : null}
    <section aria-label="试卷审核列表" aria-busy={loading} className="grid gap-3">
      {data.items.map((paper) => <article key={paper.paper_id} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 flex-1">
            <p className="text-xs font-medium text-indigo-700">{paperReviewLabel(paper)}</p>
            <h2 className="mt-1 text-lg font-semibold text-slate-950">{paper.paper_title}</h2>
            <p className="mt-1 text-xs text-slate-500">来源：{paper.source_type === 'zjw' ? '组卷网' : paper.source_type === 'local_upload' ? '本地文件' : '其他来源'}</p>
            <p className="mt-3 flex flex-wrap gap-x-4 gap-y-2 text-sm text-slate-600">
              <span>共 {paper.total_count} 题</span><span>待审 {paper.pending_count}</span><span>已通过 {paper.approved_count}</span>
              <span>已拒绝 {paper.rejected_count}</span><span>重生成中 {paper.regenerating_count}</span>
              {paper.regeneration_failed_count > 0 ? <span className="font-medium text-red-700">重生成失败 {paper.regeneration_failed_count}</span> : null}
              {paper.regenerated_pending_count > 0 ? <span className="font-medium text-amber-700">生成后待复审 {paper.regenerated_pending_count}</span> : null}
            </p>
          </div>
          <Link href={{ pathname: '/reviews', query: { paper: paper.paper_id } }} className="rounded-xl bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800" aria-label={`进入审核：${paper.paper_title}`}>进入审核</Link>
        </div>
      </article>)}
    </section>
    <Pagination page={page} pageSize={data.page_size} total={data.total} disabled={loading} onPageChange={setPage} />
  </main>
}
