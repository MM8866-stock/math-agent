/** 仿组卷网试卷列表行卡片：左侧分类缩略框 + 标题与元信息胶囊 + 右侧操作。 */

import { FileText } from 'lucide-react'
import Link from 'next/link'

import type { PaperDto } from '@/lib/api'
import { subjectLabel } from '@/lib/subjects'
import { toPaperView } from '@/lib/view-models/papers'

interface PaperLibraryRowProps {
  paper: PaperDto
  selecting: boolean
  selected: boolean
  disabled: boolean
  onToggle: () => void
}

export function PaperLibraryRow({ paper, selecting, selected, disabled, onToggle }: PaperLibraryRowProps) {
  const view = toPaperView(paper)
  const badgeTitle = view.examTypeLabel || '试卷'
  const subjectText = subjectLabel(paper.subject, '')
  const pills = [
    view.gradeLabel,
    view.yearLabel,
    view.regionLabel,
    view.schoolLabel,
    view.examTypeLabel,
  ].filter((item): item is string => Boolean(item))

  return (
    <article
      className={`flex flex-wrap items-center justify-between gap-4 px-5 py-4 transition-colors ${
        selected ? 'bg-rose-50/60' : 'bg-white hover:bg-blue-50/30'
      }`}
    >
      <div className="flex min-w-0 flex-1 items-start gap-3.5">
        {selecting ? (
          <input
            type="checkbox"
            checked={selected}
            disabled={disabled}
            onChange={onToggle}
            aria-label={`选择试卷 ${view.title}`}
            className="mt-3 size-4 shrink-0 rounded border-slate-300 text-rose-600 focus:ring-rose-500 disabled:opacity-50"
          />
        ) : null}

        <div
          aria-hidden="true"
          className="hidden h-14 w-12 shrink-0 flex-col items-center justify-between rounded-md border border-blue-200 bg-blue-50/50 p-1.5 text-center sm:flex"
        >
          <span className="line-clamp-1 text-[10px] font-medium leading-tight text-blue-600">
            {badgeTitle}
          </span>
          <div className="w-full space-y-1 px-0.5">
            <span className="block h-0.5 rounded bg-blue-200" />
            <span className="block h-0.5 w-3/4 rounded bg-blue-200" />
            <span className="block h-0.5 rounded bg-blue-200" />
          </div>
        </div>

        <div className="min-w-0 flex-1">
          <Link
            href={`/papers/${view.id}`}
            aria-disabled={disabled || undefined}
            tabIndex={disabled ? -1 : undefined}
            onClick={(event) => {
              if (disabled) event.preventDefault()
            }}
            className="block break-words text-[15px] font-semibold leading-6 text-slate-900 transition-colors hover:text-blue-600 focus-visible:outline-2 focus-visible:outline-blue-500 aria-disabled:opacity-50 [overflow-wrap:anywhere]"
          >
            {view.title}
          </Link>

          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs">
            {subjectText ? (
              <span className="rounded bg-blue-50 px-2 py-0.5 font-medium text-blue-700">
                {subjectText}
              </span>
            ) : null}
            {pills.map((pill) => (
              <span
                key={pill}
                className="rounded bg-slate-100 px-2 py-0.5 font-medium text-slate-600"
              >
                {pill}
              </span>
            ))}
            <span className="rounded bg-slate-100 px-2 py-0.5 text-slate-600">
              题量 <span className="font-semibold text-rose-600">{view.questionCount}</span>
            </span>
            <span className="rounded bg-slate-50 px-2 py-0.5 text-slate-500 ring-1 ring-inset ring-slate-200/70">
              {view.sourceProviderLabel}
            </span>
            <span className="ml-1 whitespace-nowrap text-slate-400 tabular-nums">
              {view.createdDateLabel}
            </span>
          </div>
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-2">
        {!selecting ? (
          <Link
            href={`/papers/${view.id}`}
            aria-label={`查看试卷 ${view.title}`}
            aria-disabled={disabled || undefined}
            tabIndex={disabled ? -1 : undefined}
            onClick={(event) => {
              if (disabled) event.preventDefault()
            }}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition-colors hover:border-blue-300 hover:bg-blue-50 hover:text-blue-700 focus-visible:outline-2 focus-visible:outline-blue-500 aria-disabled:opacity-50"
          >
            <FileText className="size-3.5" />
            <span>查看详情</span>
          </Link>
        ) : (
          <span className="text-xs text-slate-400">{selected ? '已选' : '未选'}</span>
        )}
      </div>
    </article>
  )
}
