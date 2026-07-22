'use client'

import type { ReviewItemDto, ReviewListParams } from '@/lib/api'
import { Pagination } from '@/components/Pagination'
import { toCandidateView } from '@/lib/view-models/candidates'


interface ReviewQueueProps {
  items: ReviewItemDto[]
  selectedId: string | null
  filters: ReviewListParams
  loading: boolean
  busy: boolean
  page: number
  pageSize: number
  total: number
  onFiltersChange: (filters: ReviewListParams) => void
  onPageChange: (page: number) => void
  onSelect: (candidateId: string) => void
}

export function ReviewQueue({
  items,
  selectedId,
  filters,
  loading,
  busy,
  page,
  pageSize,
  total,
  onFiltersChange,
  onPageChange,
  onSelect,
}: ReviewQueueProps) {
  const paperOptions = Array.from(
    new Map(items.map((item) => [item.paper_id, item.paper_title])).entries(),
  )
  const groups = [
    { route: 'required', title: '必须审核' },
    { route: 'provisional', title: '建议复核' },
  ] as const

  return (
    <aside aria-label="审核队列" className="min-h-0 rounded-xl border border-slate-200 bg-white p-4 lg:overflow-y-auto">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="font-semibold text-slate-950">审核队列</h2>
          <p className="mt-1 text-xs text-slate-500">优先处理必须审核项。</p>
        </div>
        {loading ? <span className="text-xs text-slate-500">加载中</span> : null}
      </div>

      <div className="mt-4 grid gap-3">
        <label className="grid gap-1 text-xs text-slate-600">
          审核级别
          <select
            value={filters.route || ''}
            disabled={loading || busy}
            onChange={(event) => onFiltersChange({ ...filters, route: event.target.value as ReviewListParams['route'] || undefined })}
            className="rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900"
          >
            <option value="">全部</option>
            <option value="required">必须审核</option>
            <option value="provisional">建议复核</option>
          </select>
        </label>
        <label className="grid gap-1 text-xs text-slate-600">
          试卷
          <select
            value={filters.paper_id || ''}
            disabled={loading || busy}
            onChange={(event) => onFiltersChange({ ...filters, paper_id: event.target.value || undefined })}
            className="rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900"
          >
            <option value="">全部试卷</option>
            {paperOptions.map(([paperId, paperTitle]) => <option key={paperId} value={paperId}>{paperTitle}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-xs text-slate-600">
          题型
          <select
            value={filters.question_type || ''}
            disabled={loading || busy}
            onChange={(event) => onFiltersChange({ ...filters, question_type: event.target.value || undefined })}
            className="rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900"
          >
            <option value="">全部题型</option>
            <option value="choice">选择题</option>
            <option value="fill_blank">填空题</option>
            <option value="subjective">解答题</option>
            <option value="proof">证明题</option>
          </select>
        </label>
      </div>

      {items.length === 0 && !loading ? (
        <div className="mt-6 rounded-lg border border-dashed border-slate-300 p-6 text-center text-sm text-slate-500">
          当前队列为空，可切换审核级别或返回试卷库。
        </div>
      ) : null}

      <div className="mt-5 space-y-5">
        {groups.map((group) => {
          const groupItems = items.filter((item) => item.review_route === group.route)
          if (!groupItems.length) return null
          return (
            <section key={group.route}>
              <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">{group.title} · {groupItems.length}</h3>
              <div className="mt-2 space-y-2">
                {groupItems.map((item) => {
                  const view = toCandidateView(item)
                  return (
                    <button
                      key={item.id}
                      type="button"
                      disabled={busy}
                      onClick={() => onSelect(item.id)}
                      className={`w-full rounded-lg border p-3 text-left disabled:opacity-60 ${selectedId === item.id ? 'border-slate-950 bg-slate-50' : 'border-slate-200 hover:border-slate-400'}`}
                    >
                      <span className="text-xs text-slate-500">{view.paperTitle}{view.questionNumberText ? ` · ${view.questionNumberText}` : ''}</span>
                      <span className="mt-1 block line-clamp-3 text-sm font-medium leading-6 text-slate-900">{view.stem}</span>
                    </button>
                  )
                })}
              </div>
            </section>
          )
        })}
      </div>
      <div className="mt-5 border-t border-slate-200 pt-4">
        <Pagination page={page} pageSize={pageSize} total={total} disabled={loading || busy} onPageChange={onPageChange} />
      </div>
    </aside>
  )
}
