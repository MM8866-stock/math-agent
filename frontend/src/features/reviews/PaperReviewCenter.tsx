'use client'

import Link from 'next/link'
import { createContext, type ReactNode, useContext, useCallback, useEffect, useRef, useState } from 'react'
import { Pagination } from '@/components/Pagination'
import { listReviewPapers, type PaperReviewFilter, type ReviewPaperDto } from '@/lib/api/paper-reviews'
import { replaceQueryParams } from '@/lib/browser-url'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'
import { PaperReviewDetail } from './PaperReviewDetail'
import { paperApprovalPercent, paperReviewLabel } from './paperReviewModel'

function parseInitialListState(): { status: PaperReviewFilter; page: number } {
  if (typeof window === 'undefined') return { status: 'actionable', page: 1 }
  const sp = new URLSearchParams(window.location.search)
  const rawStatus = sp.get('status')
  const status: PaperReviewFilter = rawStatus === 'all' || rawStatus === 'completed' ? rawStatus : 'actionable'
  const rawPage = Number(sp.get('page'))
  const page = Number.isInteger(rawPage) && rawPage > 1 ? rawPage : 1
  return { status, page }
}

function syncReviewListUrl(status: PaperReviewFilter, page: number) {
  if (typeof window === 'undefined' || new URLSearchParams(window.location.search).has('paper')) return
  replaceQueryParams({
    status: status !== 'actionable' ? status : undefined,
    page: page > 1 ? String(page) : undefined,
  })
}

type ListSnapshot = {
  status: PaperReviewFilter
  page: number
  data: { items: ReviewPaperDto[]; total: number; page_size: number }
}

const ReviewListContext = createContext<{
  snapshot: ListSnapshot | null
  setSnapshot: (value: ListSnapshot) => void
} | null>(null)

// 放在审核路由的共享布局中，切换查询参数时保留最近一页，退出审核或切换账号即释放。
export function ReviewListProvider({ children }: { children: ReactNode }) {
  const [snapshot, setSnapshot] = useState<ListSnapshot | null>(null)
  return <ReviewListContext.Provider value={{ snapshot, setSnapshot }}>{children}</ReviewListContext.Provider>
}

export function PaperReviewCenter({ initialPaperId: paperId }: { initialPaperId?: string | null }) {
  const session = useContext(ReviewListContext)
  const snapshot = session?.snapshot ?? null
  if (paperId) {
    const query = new URLSearchParams()
    if (snapshot && snapshot.status !== 'actionable') query.set('status', snapshot.status)
    if (snapshot && snapshot.page > 1) query.set('page', String(snapshot.page))
    return <PaperReviewDetail key={paperId} paperId={paperId} listHref={query.size ? `/reviews?${query}` : '/reviews'} />
  }
  return <PaperReviewList snapshot={snapshot} onLoaded={session?.setSnapshot} />
}

function PaperReviewList({ snapshot, onLoaded }: { snapshot: ListSnapshot | null; onLoaded?: (value: ListSnapshot) => void }) {
  const [initialState] = useState(parseInitialListState)
  const [previous] = useState(() => snapshot?.status === initialState.status && snapshot.page === initialState.page ? snapshot : null)
  const [status, setStatus] = useState<PaperReviewFilter>(initialState.status)
  const [page, setPage] = useState(initialState.page)
  const [data, setData] = useState<ListSnapshot['data']>(previous?.data ?? { items: [], total: 0, page_size: 20 })
  const [loading, setLoading] = useState(!previous)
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
      onLoaded?.({ status: filter, page: nextPage, data: result })
      setData(result)
      setError(null)
      return true
    } catch (cause) {
      if (!active.signal.aborted) setError(toErrorView(cause).message)
      return false
    } finally {
      if (!active.signal.aborted) setLoading(false)
    }
  }, [onLoaded])

  useEffect(() => {
    const timer = window.setTimeout(() => void load(status, page, previous?.status === status && previous.page === page), 0)
    return () => { window.clearTimeout(timer); controller.current?.abort() }
  }, [load, page, previous, status])
  usePolling(data.items.some((paper) => paper.regenerating_count > 0) && !loading, () => load(status, page, true), { intervalMs: 5000 })

  const updateStatus = (nextStatus: PaperReviewFilter) => {
    setLoading(true)
    setStatus(nextStatus)
    setPage(1)
    syncReviewListUrl(nextStatus, 1)
  }

  const updatePage = (nextPage: number) => {
    if (nextPage === page) return
    setLoading(true)
    setPage(nextPage)
    syncReviewListUrl(status, nextPage)
  }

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
        <select value={status} disabled={loading} onChange={(event) => updateStatus(event.target.value as PaperReviewFilter)} className="rounded-lg border border-slate-300 bg-white px-3 py-2">
          <option value="actionable">待处理</option><option value="all">全部试卷</option><option value="completed">已完成</option>
        </select>
      </label>
      <span className="text-sm text-slate-500">共 {data.total} 份试卷</span>
    </div>
    {error ? <p role="alert" className="rounded-xl bg-red-50 p-4 text-sm text-red-800">{error}</p> : null}
    {loading ? <p role="status" className="py-6 text-center text-sm text-slate-500">正在加载试卷…</p> : null}
    {!loading && !error && !data.items.length ? (
      <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-12 text-center text-slate-600">
        <p>当前没有符合条件的试卷，可切换到全部试卷查看历史结果。</p>
        <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
          {status !== 'all' ? (
            <button
              type="button"
              onClick={() => updateStatus('all')}
              className="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white hover:bg-slate-800"
            >
              查看全部试卷
            </button>
          ) : null}
          <Link
            href="/imports"
            className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            前往导入中心
          </Link>
        </div>
      </div>
    ) : null}
    <section aria-label="试卷审核列表" aria-busy={loading} className="grid gap-3">
      {data.items.map((paper) => {
        const percent = paperApprovalPercent(paper)
        return (
          <article key={paper.paper_id} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs transition-colors hover:border-slate-300">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <p className="text-xs font-medium text-indigo-700">{paperReviewLabel(paper)}</p>
                  <span className="text-xs text-slate-400">·</span>
                  <p className="text-xs text-slate-500">来源：{paper.source_type === 'zjw' ? '组卷网' : paper.source_type === 'local_upload' ? '本地文件' : '其他来源'}</p>
                </div>
                <h2 className="mt-1 text-lg font-semibold text-slate-950">{paper.paper_title}</h2>
                <div className="mt-3 max-w-md space-y-1">
                  <div className="flex items-center justify-between text-xs text-slate-500">
                    <span>审核通过进度</span>
                    <span className="font-medium tabular-nums text-slate-700">{paper.approved_count}/{paper.total_count} 题（{percent}%）</span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded-full bg-slate-100" aria-hidden="true">
                    <div
                      className={`h-full rounded-full transition-all ${percent === 100 ? 'bg-emerald-500' : 'bg-indigo-600'}`}
                      style={{ width: `${percent}%` }}
                    />
                  </div>
                </div>
                <p className="mt-3 flex flex-wrap gap-2 text-xs">
                  <span className="rounded-full bg-slate-100 px-2.5 py-1 font-medium text-slate-700">共 {paper.total_count} 题</span>
                  <span className={`rounded-full px-2.5 py-1 font-medium ${paper.pending_count > 0 ? 'bg-amber-50 text-amber-800' : 'bg-slate-100 text-slate-500'}`}>待审 {paper.pending_count}</span>
                  <span className="rounded-full bg-emerald-50 px-2.5 py-1 font-medium text-emerald-700">已通过 {paper.approved_count}</span>
                  {paper.manual_approved_count > 0 ? <span className="rounded-full bg-emerald-50 px-2.5 py-1 font-medium text-emerald-700">其中人工复审通过 {paper.manual_approved_count}</span> : null}
                  <span className={`rounded-full px-2.5 py-1 font-medium ${paper.rejected_count > 0 ? 'bg-rose-50 text-rose-700' : 'bg-slate-100 text-slate-500'}`}>已拒绝 {paper.rejected_count}</span>
                  <span className={`rounded-full px-2.5 py-1 font-medium ${paper.regenerating_count > 0 ? 'bg-blue-50 text-blue-700' : 'bg-slate-100 text-slate-500'}`}>重生成中 {paper.regenerating_count}</span>
                  {paper.regeneration_failed_count > 0 ? <span className="rounded-full bg-rose-100 px-2.5 py-1 font-semibold text-rose-800">重生成失败 {paper.regeneration_failed_count}</span> : null}
                  {paper.regenerated_pending_count > 0 ? <span className="rounded-full bg-amber-100 px-2.5 py-1 font-semibold text-amber-900">生成后待复审 {paper.regenerated_pending_count}</span> : null}
                </p>
              </div>
              <Link href={{ pathname: '/reviews', query: { paper: paper.paper_id } }} className="rounded-xl bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800" aria-label={`进入审核：${paper.paper_title}`}>进入审核</Link>
            </div>
          </article>
        )
      })}
    </section>
    <Pagination page={page} pageSize={data.page_size} total={data.total} disabled={loading} onPageChange={updatePage} />
  </main>
}
