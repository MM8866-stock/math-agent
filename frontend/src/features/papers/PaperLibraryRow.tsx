/** 试卷库单行详情；桌面对齐表头，小屏按字段折行。 */

import Link from 'next/link'

import type { PaperDto } from '@/lib/api'
import { toPaperView } from '@/lib/view-models/papers'

export const PAPER_LIST_COLUMNS = 'lg:grid-cols-[minmax(0,2fr)_minmax(0,1.6fr)_5rem_9rem_4rem]'

interface PaperLibraryRowProps {
  paper: PaperDto
  selecting: boolean
  selected: boolean
  disabled: boolean
  onToggle: () => void
}

export function PaperLibraryRow({ paper, selecting, selected, disabled, onToggle }: PaperLibraryRowProps) {
  const view = toPaperView(paper)
  return (
    <article className={`grid min-w-0 gap-x-5 gap-y-3 px-4 py-4 transition-colors sm:grid-cols-2 ${PAPER_LIST_COLUMNS} ${selected ? 'bg-rose-50/60' : 'bg-white hover:bg-slate-50/70'}`}>
      <div className="flex min-w-0 items-start gap-3 sm:col-span-2 lg:col-span-1">
        {selecting ? (
          <input
            type="checkbox"
            checked={selected}
            disabled={disabled}
            onChange={onToggle}
            aria-label={`选择试卷 ${view.title}`}
            className="mt-1 size-4 shrink-0 rounded border-slate-300 text-rose-600 focus:ring-rose-500 disabled:opacity-50"
          />
        ) : null}
        <div className="min-w-0 flex-1">
          <h2 className="break-words text-sm font-semibold leading-6 text-slate-900 [overflow-wrap:anywhere]">{view.title}</h2>
          <p className="mt-1 break-words text-xs leading-5 text-slate-500 [overflow-wrap:anywhere]">
            <span className="sr-only">学科、年级及考试信息：</span>{view.metadataLabel}
          </p>
        </div>
      </div>
      <div className="min-w-0 text-xs sm:col-span-2 lg:col-span-1">
        <span className="mb-1 mr-2 inline-block text-slate-500 lg:hidden">来源</span>
        <span className="inline-flex rounded-md bg-slate-100 px-2 py-0.5 font-medium text-slate-700">{view.sourceProviderLabel}</span>
        <p title={view.sourceDetail} className="mt-1 line-clamp-2 break-words leading-5 text-slate-500 [overflow-wrap:anywhere]">{view.sourceDetail}</p>
      </div>
      <p className="text-xs leading-6 text-slate-700">
        <span className="mr-2 text-slate-500 lg:hidden">题数</span>{view.questionCountLabel}
      </p>
      <p className="text-xs leading-6 text-slate-600">
        <span className="mr-2 text-slate-500 lg:hidden">入库时间</span>
        <span className="whitespace-nowrap tabular-nums">{view.createdAtLabel}</span>
      </p>
      <div className="flex items-start lg:justify-end">
        {!selecting ? (
          <Link
            href={`/papers/${view.id}`}
            aria-label={`查看试卷 ${view.title}`}
            aria-disabled={disabled || undefined}
            tabIndex={disabled ? -1 : undefined}
            onClick={(event) => { if (disabled) event.preventDefault() }}
            className="rounded-md px-2 py-1 text-xs font-medium text-indigo-700 transition-colors hover:bg-indigo-50 focus-visible:outline-2 focus-visible:outline-indigo-500 aria-disabled:opacity-50"
          >
            详情
          </Link>
        ) : <span className="text-xs leading-6 text-slate-400">{selected ? '已选' : '未选'}</span>}
      </div>
    </article>
  )
}
