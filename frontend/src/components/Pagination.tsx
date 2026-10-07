// 模块职责：前端可复用界面组件（frontend/src/components/Pagination.tsx）。
/**
 * 模块职责：列表分页控件，负责页码展示与翻页回调。
 */

import { ChevronLeft, ChevronRight } from 'lucide-react'


interface PaginationProps {
  page: number
  pageSize: number
  total: number
  disabled?: boolean
  onPageChange: (page: number) => void
}

/** 渲染分页条：展示当前页与总数，通过回调切换上一页/下一页。 */
export function Pagination({
  page,
  pageSize,
  total,
  disabled = false,
  onPageChange,
}: PaginationProps) {
  // 只有一页时整条分页不渲染，避免在列表底部留下空白占位。
  const pageCount = Math.max(1, Math.ceil(total / pageSize))
  if (total <= pageSize && page === 1) return null

  return (
    <nav aria-label="分页" className="flex min-h-10 flex-wrap items-center justify-between gap-3">
      <span className="text-xs text-slate-500">
        第 {page} / {pageCount} 页 · 共 {total} 条
      </span>
      <div className="flex gap-2">
        <button
          type="button"
          title="上一页"
          aria-label="上一页"
          disabled={disabled || page <= 1}
          onClick={() => onPageChange(page - 1)}
          className="inline-flex size-9 items-center justify-center rounded-lg border border-slate-300 bg-white text-slate-700 hover:bg-slate-50 disabled:opacity-40"
        >
          <ChevronLeft aria-hidden="true" className="size-4" />
        </button>
        <button
          type="button"
          title="下一页"
          aria-label="下一页"
          disabled={disabled || page >= pageCount}
          onClick={() => onPageChange(page + 1)}
          className="inline-flex size-9 items-center justify-center rounded-lg border border-slate-300 bg-white text-slate-700 hover:bg-slate-50 disabled:opacity-40"
        >
          <ChevronRight aria-hidden="true" className="size-4" />
        </button>
      </div>
    </nav>
  )
}
