// 模块职责：前端业务功能模块（frontend/src/features/reviews/ReviewQueue.tsx）。
/**
 * 模块职责：审核队列列表，含筛选、分页、勾选与批量操作。
 */

'use client'

import type { ReviewItemDto, ReviewListParams } from '@/lib/api'
import { QuestionContent } from '@/components/QuestionContent'
import { RecognitionStatus } from './RecognitionReview'
import { Pagination } from '@/components/Pagination'
import { toCandidateView } from '@/lib/view-models/candidates'


interface ReviewQueueProps {
  items: ReviewItemDto[]
  selectedId: string | null
  selectedIds: Set<string>
  canDelete: boolean
  filters: ReviewListParams
  loading: boolean
  busy: boolean
  page: number
  pageSize: number
  total: number
  onFiltersChange: (filters: ReviewListParams) => void
  onPageChange: (page: number) => void
  onSelect: (candidateId: string) => void
  onToggle: (candidateId: string) => void
  onToggleAll: () => void
  onBatchAction: (action: 'approve' | 'reject' | 'delete') => void
}

/** 渲染审核队列：筛选条、候选项列表、批量操作与分页。 */
export function ReviewQueue({
  items,
  selectedId,
  selectedIds,
  canDelete,
  filters,
  loading,
  busy,
  page,
  pageSize,
  total,
  onFiltersChange,
  onPageChange,
  onSelect,
  onToggle,
  onToggleAll,
  onBatchAction,
}: ReviewQueueProps) {
  const paperOptions = Array.from(
    new Map(items.map((item) => [item.paper_id, item.paper_title])).entries(),
  )
  const groups = [
    { route: 'required', title: '必须审核' },
    { route: 'provisional', title: '建议复核' },
  ] as const
  const allSelected = items.length > 0 && items.every((item) => selectedIds.has(item.id))
  const hasProvisional = items.some((item) => selectedIds.has(item.id) && item.review_route === 'provisional')

  return (
    <section aria-label="审核队列" className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="font-semibold text-slate-950">待审核题干</h2>
          <p className="mt-1 text-xs text-slate-500">点开一道题后再对照来源审核。</p>
        </div>
        {loading ? <span className="text-xs text-slate-500">加载中</span> : null}
      </div>

      <div className="mt-4 grid gap-3 md:grid-cols-3">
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

      {items.length ? (
        <div className="mt-5 flex flex-wrap items-center gap-2 border-y border-slate-200 py-3">
          <label className="mr-2 inline-flex cursor-pointer items-center gap-2 text-sm text-slate-700">
            <input type="checkbox" checked={allSelected} disabled={loading || busy} onChange={onToggleAll} className="size-4 accent-slate-950" />
            全选本页
          </label>
          <span className="mr-auto text-xs text-slate-500">已选 {selectedIds.size} 题</span>
          <button type="button" disabled={!selectedIds.size || loading || busy} onClick={() => onBatchAction('approve')} className="rounded-lg bg-slate-950 px-3 py-2 text-sm font-medium text-white disabled:opacity-40">批量通过</button>
          <button type="button" disabled={!selectedIds.size || loading || busy} onClick={() => onBatchAction('reject')} className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 disabled:opacity-40">批量拒绝</button>
          {canDelete ? <button type="button" disabled={!selectedIds.size || hasProvisional || loading || busy} title={hasProvisional ? '建议复核题已入库，不能在这里删除' : undefined} onClick={() => onBatchAction('delete')} className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 disabled:opacity-40">批量删除</button> : null}
          {hasProvisional ? <p className="w-full text-xs text-slate-500">选中了建议复核题；删除仅适用于尚未入库的必须审核题。</p> : null}
        </div>
      ) : null}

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
                    <div key={item.id} className={`flex items-start gap-3 rounded-lg border p-3 ${selectedId === item.id ? 'border-slate-950 bg-slate-50' : 'border-slate-200 hover:border-slate-400'}`}>
                      <input
                        type="checkbox"
                        aria-label={`选择${view.paperTitle}${view.questionNumberText ? ` ${view.questionNumberText}` : ''}`}
                        checked={selectedIds.has(item.id)}
                        disabled={loading || busy}
                        onChange={() => onToggle(item.id)}
                        className="mt-1 size-4 shrink-0 accent-slate-950"
                      />
                      <button type="button" disabled={loading || busy} onClick={() => onSelect(item.id)} className="min-w-0 flex-1 text-left disabled:opacity-60">
                        <span className="text-xs text-slate-500">{view.paperTitle}{view.questionNumberText ? ` · ${view.questionNumberText}` : ''}</span>
                        <span className="mt-1 block"><RecognitionStatus review={item.recognition_review} /></span>
                        <QuestionContent text={view.stem || '暂无题干'} className="mt-1 line-clamp-3 text-sm font-medium leading-6 text-slate-900" />
                      </button>
                    </div>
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
    </section>
  )
}
