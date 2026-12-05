// 模块职责：前端业务功能模块（frontend/src/features/reviews/ReviewQueue.tsx）。
/**
 * 模块职责：审核队列列表，含筛选、分页、勾选与批量操作。
 */

'use client'

import Link from 'next/link'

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
    { route: 'required', title: '必须审核', hint: '存在识别疑问、缺失或疑似重复，人工确认后才会入库' },
    { route: 'provisional', title: '建议复核', hint: '系统已暂存通过，建议抽检核对原图内容' },
  ] as const
  const hasFilters = Boolean(filters.route || filters.paper_id || filters.question_type)
  const allSelected = items.length > 0 && items.every((item) => selectedIds.has(item.id))
  const hasProvisional = items.some((item) => selectedIds.has(item.id) && item.review_route === 'provisional')

  return (
    <section aria-label="审核队列" className="card-elevated rounded-xl border border-slate-200/80 bg-white p-4.5">
      <div className="flex items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center rounded-md bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700 ring-1 ring-inset ring-indigo-700/10">
              人工复核
            </span>
          </div>
          <h2 className="mt-1 font-bold text-slate-900">待审核题干</h2>
          <p className="mt-0.5 text-xs text-slate-500">点开题目可对照来源原文进行核对与修改。</p>
        </div>
        {loading ? <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-500 animate-pulse">加载中</span> : null}
      </div>

      <div className="mt-4 grid gap-2.5 md:grid-cols-3">
        <label className="grid gap-1.5 text-xs font-medium text-slate-600">
          审核级别
          <select
            value={filters.route || ''}
            disabled={loading || busy}
            onChange={(event) => onFiltersChange({ ...filters, route: event.target.value as ReviewListParams['route'] || undefined })}
            className="rounded-lg border border-slate-300 bg-slate-50/50 px-3 py-2 text-sm text-slate-900 outline-none transition-colors focus:border-indigo-500 focus:bg-white focus:ring-2 focus:ring-indigo-500/20"
          >
            <option value="">全部</option>
            <option value="required">必须审核</option>
            <option value="provisional">建议复核</option>
          </select>
        </label>
        <label className="grid gap-1.5 text-xs font-medium text-slate-600">
          试卷
          <select
            value={filters.paper_id || ''}
            disabled={loading || busy}
            onChange={(event) => onFiltersChange({ ...filters, paper_id: event.target.value || undefined })}
            className="rounded-lg border border-slate-300 bg-slate-50/50 px-3 py-2 text-sm text-slate-900 outline-none transition-colors focus:border-indigo-500 focus:bg-white focus:ring-2 focus:ring-indigo-500/20"
          >
            <option value="">全部试卷</option>
            {paperOptions.map(([paperId, paperTitle]) => <option key={paperId} value={paperId}>{paperTitle}</option>)}
          </select>
        </label>
        <label className="grid gap-1.5 text-xs font-medium text-slate-600">
          题型
          <select
            value={filters.question_type || ''}
            disabled={loading || busy}
            onChange={(event) => onFiltersChange({ ...filters, question_type: event.target.value || undefined })}
            className="rounded-lg border border-slate-300 bg-slate-50/50 px-3 py-2 text-sm text-slate-900 outline-none transition-colors focus:border-indigo-500 focus:bg-white focus:ring-2 focus:ring-indigo-500/20"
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
        <div className="mt-4 flex flex-wrap items-center gap-2 rounded-xl bg-slate-50/80 p-2.5 border border-slate-200/60">
          <label className="mr-2 inline-flex cursor-pointer items-center gap-2 text-sm font-medium text-slate-700">
            <input type="checkbox" checked={allSelected} disabled={loading || busy} onChange={onToggleAll} className="size-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500" />
            全选本页
          </label>
          <span className="mr-auto text-xs font-medium text-slate-500">已选 {selectedIds.size} 题</span>
          <button type="button" disabled={!selectedIds.size || loading || busy} onClick={() => onBatchAction('approve')} className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white shadow-2xs hover:bg-emerald-700 disabled:opacity-40">批量通过</button>
          <button type="button" disabled={!selectedIds.size || loading || busy} onClick={() => onBatchAction('reject')} className="rounded-lg border border-rose-200 bg-white px-3 py-1.5 text-xs font-medium text-rose-700 shadow-2xs hover:bg-rose-50 disabled:opacity-40">批量拒绝</button>
          {canDelete ? <button type="button" disabled={!selectedIds.size || hasProvisional || loading || busy} title={hasProvisional ? '建议复核题已入库，不能在这里删除' : undefined} onClick={() => onBatchAction('delete')} className="rounded-lg border border-rose-200 bg-white px-3 py-1.5 text-xs font-medium text-rose-700 shadow-2xs hover:bg-rose-50 disabled:opacity-40">批量删除</button> : null}
          {hasProvisional ? <p className="w-full text-[11px] text-slate-500">选中了建议复核题；删除仅适用于尚未入库的必须审核题。</p> : null}
        </div>
      ) : null}

      {items.length === 0 && !loading ? (
        <div className="mt-6 rounded-xl border border-dashed border-slate-300 p-8 text-center text-sm text-slate-500">
          <p>当前队列为空，可切换审核级别或返回试卷库。</p>
          <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
            {hasFilters ? (
              <button
                type="button"
                disabled={busy}
                onClick={() => onFiltersChange({})}
                className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                清空队列筛选
              </button>
            ) : null}
            <Link
              href="/papers"
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              查看试卷库
            </Link>
          </div>
        </div>
      ) : null}

      <div className="mt-5 space-y-5">
        {groups.map((group) => {
          const groupItems = items.filter((item) => item.review_route === group.route)
          if (!groupItems.length) return null
          const isRequired = group.route === 'required'
          return (
            <section key={group.route}>
              <div className="flex flex-wrap items-center gap-2">
                <span className={`inline-flex items-center rounded-md px-2 py-0.5 text-xs font-semibold ${
                  isRequired ? 'bg-rose-50 text-rose-700 border border-rose-200/60' : 'bg-amber-50 text-amber-800 border border-amber-200/60'
                }`}>
                  {group.title} · {groupItems.length}
                </span>
                <span className="text-[11px] text-slate-500">{group.hint}</span>
              </div>
              <div className="mt-2.5 space-y-2">
                {groupItems.map((item) => {
                  const view = toCandidateView(item)
                  const isSelected = selectedId === item.id
                  return (
                    <div
                      key={item.id}
                      className={`flex items-start gap-3 rounded-xl border p-3 transition-all ${
                        isSelected
                          ? 'border-indigo-500 bg-indigo-50/25 ring-1 ring-indigo-300/40 shadow-xs'
                          : 'border-slate-200/80 bg-white hover:border-slate-300 hover:bg-slate-50/40'
                      }`}
                    >
                      <input
                        type="checkbox"
                        aria-label={`选择${view.paperTitle}${view.questionNumberText ? ` ${view.questionNumberText}` : ''}`}
                        checked={selectedIds.has(item.id)}
                        disabled={loading || busy}
                        onChange={() => onToggle(item.id)}
                        className="mt-1 size-4 shrink-0 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                      />
                      <button type="button" disabled={loading || busy} onClick={() => onSelect(item.id)} className="min-w-0 flex-1 text-left disabled:opacity-60">
                        <span className="text-xs font-medium text-slate-500">{view.paperTitle}{view.questionNumberText ? ` · ${view.questionNumberText}` : ''}</span>
                        <span className="mt-1 block">{item.manual_content_required ? <span className="text-xs font-medium text-amber-800">待人工补录 · 题型与内容未确认</span> : <RecognitionStatus review={item.recognition_review} />}</span>
                        <QuestionContent text={view.stem || (item.manual_content_required ? '待补录：请打开原图对照录入题干' : '暂无题干')} className="mt-1 line-clamp-3 text-sm font-medium leading-6 text-slate-900" />
                      </button>
                    </div>
                  )
                })}
              </div>
            </section>
          )
        })}
      </div>
      <div className="mt-5 border-t border-slate-200/80 pt-4">
        <Pagination page={page} pageSize={pageSize} total={total} disabled={loading || busy} onPageChange={onPageChange} />
      </div>
    </section>
  )
}
