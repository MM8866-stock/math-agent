'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Pagination } from '@/components/Pagination'
import { QuestionContent } from '@/components/QuestionContent'
import { listPaperCandidates, type PaperCandidateDto, type PaperCandidateFilter, type PaperApprovalResultDto } from '@/lib/api/paper-reviews'
import { usePolling } from '@/lib/hooks/usePolling'
import { PaperReviewProblem, paperReviewError } from './paperReviewErrors'
import { PaperApprovalButton } from './PaperApprovalButton'
import { CandidateReviewRecord } from './CandidateReviewRecord'
import { ReviewWorkbench } from './ReviewWorkbench'
import { candidateReviewLabel, isPendingReview } from './paperReviewModel'

const filters: { value: PaperCandidateFilter; label: string }[] = [
  { value: 'all', label: '全部当前题目' }, { value: 'pending', label: '待审核／复审' },
  { value: 'approved', label: '已通过' }, { value: 'rejected', label: '已拒绝' },
  { value: 'regenerating', label: '重生成中' }, { value: 'failed', label: '重生成失败' }, { value: 'history', label: '历史版本' },
]

export function PaperReviewDetail({ paperId }: { paperId: string }) {
  const [filter, setFilter] = useState<PaperCandidateFilter>('all')
  const [page, setPage] = useState(1)
  const [revision, setRevision] = useState(0)
  const [data, setData] = useState<{ items: PaperCandidateDto[]; total: number; page_size: number }>({ items: [], total: 0, page_size: 20 })
  const [title, setTitle] = useState('本试卷')
  const [selected, setSelected] = useState<PaperCandidateDto | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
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
      if (result.items[0]) setTitle(result.items[0].paper_title)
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
  usePolling(!selected && !loading && !busy && filter !== 'history', () => load(filter, page, true), { intervalMs: 5000 })

  const returnToPaper = useCallback(() => { setSelected(null); setRevision((value) => value + 1) }, [])
  const completed = (result: PaperApprovalResultDto) => {
    if (result.paper_registered) {
      const repairs = result.regeneration_queued
        ? `已安排 ${result.regeneration_queued} 道拒绝题重生成，新结果仍需人工复审。` : ''
      setNotice(`${result.approved ? `已通过 ${result.approved} 道题，` : ''}试卷已登记，在试卷库可见。${repairs}`)
    } else {
      const progress = result.approved || result.regeneration_queued
        ? `已通过 ${result.approved} 道题，已安排 ${result.regeneration_queued} 道拒绝题重生成。` : ''
      setNotice(`${progress}本卷尚未登记到试卷库，请查看剩余审核／重生成进度；生成结果仍需人工复审后再确认。`)
    }
    setRevision((value) => value + 1)
  }

  if (selected && filter !== 'history' && isPendingReview(selected)) {
    return <ReviewWorkbench key={selected.id} initialPaperId={paperId} initialCandidateId={selected.id} onExit={returnToPaper} />
  }
  if (selected) {
    return <CandidateReviewRecord key={`${selected.id}:${selected.version}`} item={selected} history={filter === 'history'} onClose={returnToPaper}
      onChanged={(message) => { setNotice(message); returnToPaper() }} />
  }

  return <main className="mx-auto w-full max-w-6xl space-y-5 p-4 sm:p-6 lg:p-8">
    <header className="flex flex-wrap items-start justify-between gap-4">
      <div>
        <Link href="/reviews" onNavigate={(event) => { if (busy) event.preventDefault() }} aria-disabled={busy} className="text-sm font-medium text-indigo-700 hover:underline">← 返回试卷列表</Link>
        <h1 className="mt-2 text-2xl font-bold text-slate-950">{title}</h1>
        <p className="mt-2 text-sm text-slate-600">拒绝题不会消失。通过试卷时仅重生成拒绝题，不影响其他已通过题。</p>
      </div>
      <div className="flex items-center gap-2">
        <button type="button" disabled={busy || loading} onClick={() => setRevision((value) => value + 1)} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:opacity-50">刷新题目</button>
        <PaperApprovalButton paperId={paperId} title={title} disabled={loading} onBusy={setBusy} onCompleted={completed} onUncertain={() => setRevision((value) => value + 1)} />
      </div>
    </header>
    {notice ? <p role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-900">{notice}</p> : null}
    {error ? <p role="alert" className="rounded-xl bg-red-50 p-4 text-sm text-red-800">{error}</p> : null}
    <div className="flex flex-wrap items-center justify-between gap-3">
      <label className="flex items-center gap-2 text-sm font-medium">题目状态
        <select value={filter} disabled={loading || busy} onChange={(event) => { setFilter(event.target.value as PaperCandidateFilter); setPage(1) }} className="rounded-lg border border-slate-300 bg-white px-3 py-2">
          {filters.map((entry) => <option key={entry.value} value={entry.value}>{entry.label}</option>)}
        </select>
      </label>
      <span className="text-sm text-slate-500">当前筛选 {data.total} 题{filter === 'history' ? ' · 历史版本不计入当前待办' : ''}</span>
    </div>
    {loading ? <p role="status" className="text-sm text-slate-500">正在加载题目…</p> : null}
    {!loading && !error && !data.items.length ? <p className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-slate-600">当前筛选下没有题目。可切换到全部当前题目或历史版本。</p> : null}
    <ol aria-label="本卷题目" aria-busy={loading} className="space-y-3">
      {data.items.map((item) => <li key={item.id} className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-3 text-xs"><span className="font-semibold text-slate-700">第 {item.question_no || item.source_order} 题</span><span className={item.status === 'rejected' ? 'font-medium text-rose-700' : 'font-medium text-indigo-700'}>{candidateReviewLabel(item)}</span><span className="text-slate-400">v{item.version}</span></div>
            <QuestionContent text={item.stem_text || '暂无题干'} className="mt-2 max-h-32 overflow-hidden text-sm leading-7 text-slate-800" />
            {item.rejection_reason ? <p className="mt-2 whitespace-pre-wrap break-words text-sm text-rose-800">修改建议：{item.rejection_reason}</p> : null}
            {item.regeneration_error ? <p className="mt-2 text-sm text-red-700">失败原因：{item.regeneration_error}</p> : null}
          </div>
          <button type="button" disabled={loading || busy} onClick={() => setSelected(item)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:opacity-50">
            {filter !== 'history' && isPendingReview(item) ? '审核题目' : item.status === 'rejected' ? '查看拒绝记录' : '查看题目'}
          </button>
        </div>
      </li>)}
    </ol>
    <Pagination page={page} pageSize={data.page_size} total={data.total} disabled={loading || busy} onPageChange={setPage} />
  </main>
}
