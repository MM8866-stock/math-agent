'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Pagination } from '@/components/Pagination'
import { QuestionContent } from '@/components/QuestionContent'
import { finalizePaperPartial, listPaperCandidates, type PaperCandidateDto, type PaperCandidateFilter, type PaperReviewSummaryDto } from '@/lib/api/paper-reviews'
import { replaceQueryParams } from '@/lib/browser-url'
import { usePolling } from '@/lib/hooks/usePolling'
import { PaperReviewProblem, paperReviewError } from './paperReviewErrors'
import { CandidateReviewRecord } from './CandidateReviewRecord'
import { ReviewWorkbench } from './ReviewWorkbench'
import { candidateReviewLabel, isPendingReview, paperApprovalPercent } from './paperReviewModel'

const filters: { value: PaperCandidateFilter; label: string }[] = [
  { value: 'all', label: '全部当前题目' }, { value: 'pending', label: '待审核／复审' },
  { value: 'approved', label: '已通过' }, { value: 'manual_approved', label: '人工复审通过' }, { value: 'rejected', label: '已拒绝' },
  { value: 'regenerating', label: '重生成中' }, { value: 'failed', label: '重生成失败' }, { value: 'history', label: '历史版本' },
]

function parseInitialDetailState(): { filter: PaperCandidateFilter; page: number } {
  if (typeof window === 'undefined') return { filter: 'pending', page: 1 }
  const sp = new URLSearchParams(window.location.search)
  const rawFilter = sp.get('filter')
  const filter: PaperCandidateFilter = filters.some((entry) => entry.value === rawFilter)
    ? (rawFilter as PaperCandidateFilter)
    : 'pending'
  const rawPage = Number(sp.get('page'))
  const page = Number.isInteger(rawPage) && rawPage > 1 ? rawPage : 1
  return { filter, page }
}

function syncDetailUrl(filter: PaperCandidateFilter, page: number) {
  replaceQueryParams({
    filter: filter !== 'pending' ? filter : undefined,
    page: page > 1 ? String(page) : undefined,
  })
}

export function PaperReviewDetail({ paperId, listHref = '/reviews' }: { paperId: string; listHref?: string }) {
  const [initialState] = useState(parseInitialDetailState)
  const [filter, setFilter] = useState<PaperCandidateFilter>(initialState.filter)
  const [page, setPage] = useState(initialState.page)
  const [revision, setRevision] = useState(0)
  const [data, setData] = useState<{ items: PaperCandidateDto[]; total: number; page_size: number; paper?: PaperReviewSummaryDto | null }>({ items: [], total: 0, page_size: 20, paper: null })
  const [title, setTitle] = useState('本试卷')
  const [selected, setSelected] = useState<PaperCandidateDto | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [confirmPartial, setConfirmPartial] = useState(false)
  const [partialBusy, setPartialBusy] = useState(false)
  const controller = useRef<AbortController | null>(null)

  const load = useCallback(async (status: PaperCandidateFilter, nextPage: number, silent = false) => {
    controller.current?.abort()
    const active = new AbortController()
    controller.current = active
    if (!silent) setLoading(true)
    try {
      const result = await listPaperCandidates(paperId, { status, page: nextPage }, active.signal)
      if (active.signal.aborted) return false
      if (result.items.some((item) => item.paper_id !== paperId)) throw new PaperReviewProblem('服务端返回了其他试卷的题目，已停止展示。')
      if (!result.items.length && result.total > 0 && nextPage > 1) {
        setPage(Math.ceil(result.total / result.page_size))
        return true
      }
      setData(result)
      if (result.paper?.paper_title) {
        setTitle(result.paper.paper_title)
      } else if (result.items[0]) {
        setTitle(result.items[0].paper_title)
      }
      setError(null)
      return true
    } catch (cause) {
      if (!active.signal.aborted) setError(paperReviewError(cause))
      return false
    } finally {
      if (!active.signal.aborted) setLoading(false)
    }
  }, [paperId])

  useEffect(() => {
    const timer = window.setTimeout(() => void load(filter, page), 0)
    return () => { window.clearTimeout(timer); controller.current?.abort() }
  }, [filter, load, page, revision])
  const shouldPoll = !selected && !loading && filter !== 'history' && (
    filter === 'regenerating'
    || data.items.some((item) => item.regeneration_status === 'queued' || item.regeneration_status === 'running')
  )
  usePolling(shouldPoll, () => load(filter, page, true), { intervalMs: 5000 })

  const registerPartial = async () => {
    setPartialBusy(true)
    setError(null)
    try {
      const result = await finalizePaperPartial(paperId)
      if (result.status === 'awaiting') {
        setError('目前没有已通过且凭证有效的题可登记。')
      } else {
        setNotice(result.held_count > 0
          ? `已登记 ${result.published_count} 题；另有 ${result.held_count} 题待审核，通过后会自动补入。`
          : `已登记 ${result.published_count} 题，本卷已全部登记。`)
        setRevision((value) => value + 1)
      }
    } catch (cause) {
      setError(paperReviewError(cause))
    } finally {
      setConfirmPartial(false)
      setPartialBusy(false)
    }
  }

  const returnToPaper = useCallback(() => { setSelected(null); setRevision((value) => value + 1) }, [])
  const changeFilter = (nextFilter: PaperCandidateFilter) => {
    setFilter(nextFilter)
    setPage(1)
    syncDetailUrl(nextFilter, 1)
  }
  const changePage = (nextPage: number) => {
    setPage(nextPage)
    syncDetailUrl(filter, nextPage)
  }

  if (selected && filter !== 'history' && isPendingReview(selected)) {
    return <ReviewWorkbench key={selected.id} initialPaperId={paperId} initialCandidateId={selected.id} onExit={returnToPaper} />
  }
  if (selected) {
    return <CandidateReviewRecord key={`${selected.id}:${selected.version}`} item={selected} history={filter === 'history'} onClose={returnToPaper}
      onChanged={(message) => { setNotice(message); returnToPaper() }} />
  }

  const paperSummary = data.paper ?? null
  const optionCount = (value: PaperCandidateFilter): number | null => {
    if (!paperSummary) return null
    if (value === 'all') return paperSummary.total_count
    if (value === 'pending') return paperSummary.pending_count
    if (value === 'approved') return paperSummary.approved_count
    if (value === 'manual_approved') return paperSummary.manual_approved_count ?? null
    if (value === 'rejected') return paperSummary.rejected_count
    if (value === 'regenerating') return paperSummary.regenerating_count
    if (value === 'failed') return paperSummary.regeneration_failed_count
    return null
  }
  const approvalPercent = paperSummary ? paperApprovalPercent(paperSummary) : null
  // approved_count 已包含人工复审通过的题，不能再与 manual_approved_count 相加。
  const approvedTotal = paperSummary?.approved_count ?? 0
  const unresolvedTotal = paperSummary ? paperSummary.pending_count + paperSummary.rejected_count : 0
  const canRegisterPartial = approvedTotal > 0 && unresolvedTotal > 0

  return <main className="mx-auto w-full max-w-6xl space-y-5 p-4 sm:p-6 lg:p-8">
    <header className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-0 flex-1">
        <Link href={listHref} className="text-sm font-medium text-indigo-700 hover:underline">← 返回试卷列表</Link>
        <h1 className="mt-2 text-2xl font-bold text-slate-950">{title}</h1>
        <p className="mt-1.5 text-sm text-slate-600">全部题目审核通过后会自动登记到试卷库，无需再次确认。</p>
        {paperSummary && approvalPercent !== null ? (
          <div className="mt-3 max-w-md space-y-1">
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>整卷进度</span>
              <span className="font-medium tabular-nums text-slate-700">
                已通过 {paperSummary.approved_count}/{paperSummary.total_count} 题（{approvalPercent}%）
                {paperSummary.pending_count > 0 ? ` · 待审 ${paperSummary.pending_count}` : ''}
                {paperSummary.rejected_count > 0 ? ` · 已拒绝 ${paperSummary.rejected_count}` : ''}
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-slate-100" aria-hidden="true">
              <div
                className={`h-full rounded-full transition-all ${approvalPercent === 100 ? 'bg-emerald-500' : 'bg-indigo-600'}`}
                style={{ width: `${approvalPercent}%` }}
              />
            </div>
          </div>
        ) : null}
      </div>
      <div className="flex items-center gap-2">
        <button type="button" disabled={loading} onClick={() => setRevision((value) => value + 1)} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:opacity-50">刷新题目</button>
        <Link href="/papers" className="rounded-xl bg-slate-950 px-4 py-2 text-sm font-semibold text-white hover:bg-slate-800">前往试卷库</Link>
      </div>
    </header>
    {canRegisterPartial ? (
      <section aria-label="部分登记" className="rounded-xl border border-slate-200 bg-white p-4 text-sm text-slate-700">
        <p>还有 {unresolvedTotal} 题未审完。可以先登记已通过的 {approvedTotal} 题，其余题通过后会自动按原题序补入。仅组卷网试卷支持。</p>
        {confirmPartial ? (
          <div className="mt-3 flex gap-2">
            <button type="button" disabled={partialBusy} onClick={() => void registerPartial()} className="rounded-lg bg-indigo-600 px-3 py-2 font-medium text-white hover:bg-indigo-700 disabled:opacity-50">确认登记已通过的题</button>
            <button type="button" disabled={partialBusy} onClick={() => setConfirmPartial(false)} className="rounded-lg border border-slate-300 px-3 py-2 disabled:opacity-50">取消</button>
          </div>
        ) : (
          <button type="button" onClick={() => setConfirmPartial(true)} className="mt-3 rounded-lg border border-slate-300 bg-white px-3 py-2 font-medium hover:bg-slate-50">先登记已通过的题</button>
        )}
      </section>
    ) : null}
    {notice ? <p role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-900">{notice}</p> : null}
    {error ? <p role="alert" className="rounded-xl bg-red-50 p-4 text-sm text-red-800">{error}</p> : null}
    <div className="flex flex-wrap items-center justify-between gap-3">
      <label className="flex items-center gap-2 text-sm font-medium">题目状态
        <select value={filter} disabled={loading} onChange={(event) => changeFilter(event.target.value as PaperCandidateFilter)} className="rounded-lg border border-slate-300 bg-white px-3 py-2">
          {filters.map((entry) => {
            const count = optionCount(entry.value)
            return <option key={entry.value} value={entry.value}>{count !== null ? `${entry.label}（${count}）` : entry.label}</option>
          })}
        </select>
      </label>
      <span className="text-sm text-slate-500">当前筛选 {data.total} 题{filter === 'history' ? ' · 历史版本不计入当前待办' : ''}</span>
    </div>
    {loading ? <p role="status" className="text-sm text-slate-500">正在加载题目…</p> : null}
    {!loading && !error && !data.items.length ? (
      <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-slate-600">
        <p>{filter === 'pending' ? '当前没有待审核／复审题目。可查看全部当前题目确认是否已全部入库。' : '当前筛选下没有题目。可切换到全部当前题目或历史版本。'}</p>
        <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
          {filter !== 'all' ? (
            <button
              type="button"
              onClick={() => changeFilter('all')}
              className="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white hover:bg-slate-800"
            >
              查看全部当前题目
            </button>
          ) : null}
          {filter === 'pending' ? (
            <button
              type="button"
              onClick={() => changeFilter('rejected')}
              className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              查看已拒绝题目
            </button>
          ) : null}
        </div>
      </div>
    ) : null}
    <ol aria-label="本卷题目" aria-busy={loading} className="space-y-3">
      {data.items.map((item) => {
        const actionable = filter !== 'history' && isPendingReview(item)
        return (
          <li key={item.id} className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-3 text-xs"><span className="font-semibold text-slate-700">第 {item.question_no || item.source_order} 题</span><span className={item.status === 'rejected' ? 'font-medium text-rose-700' : 'font-medium text-indigo-700'}>{candidateReviewLabel(item)}</span><span className="text-slate-400">v{item.version}</span></div>
                <QuestionContent text={item.stem_text || '暂无题干'} className="mt-2 max-h-32 overflow-hidden text-sm leading-7 text-slate-800" />
                {item.rejection_reason ? <p className="mt-2 whitespace-pre-wrap break-words text-sm text-rose-800">修改建议：{item.rejection_reason}</p> : null}
                {item.regeneration_error ? <p className="mt-2 text-sm text-red-700">失败原因：{item.regeneration_error}</p> : null}
              </div>
              <button
                type="button"
                disabled={loading}
                onClick={() => setSelected(item)}
                className={`rounded-lg px-3 py-2 text-sm font-medium disabled:opacity-50 ${
                  actionable
                    ? 'bg-indigo-600 text-white hover:bg-indigo-700'
                    : 'border border-slate-300 text-slate-700 hover:bg-slate-50'
                }`}
              >
                {actionable ? '审核题目' : item.status === 'rejected' ? '查看拒绝记录' : '查看题目'}
              </button>
            </div>
          </li>
        )
      })}
    </ol>
    <Pagination page={page} pageSize={data.page_size} total={data.total} disabled={loading} onPageChange={changePage} />
  </main>
}
