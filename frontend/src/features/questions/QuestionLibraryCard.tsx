// 模块职责：前端业务功能模块（frontend/src/features/questions/QuestionLibraryCard.tsx）。

'use client'

import Link from 'next/link'

import { QuestionContent } from '@/components/QuestionContent'
import type { QuestionDto } from '@/lib/api'
import { toQuestionView } from '@/lib/view-models/questions'

interface QuestionLibraryCardProps {
  question: QuestionDto
  selecting: boolean
  selected: boolean
  disabled: boolean
  onToggle: () => void
  onDelete?: () => void
}

export function QuestionLibraryCard({
  question,
  selecting,
  selected,
  disabled,
  onToggle,
  onDelete,
}: QuestionLibraryCardProps) {
  const view = toQuestionView(question)
  const isProvisional = question.quality_status === 'provisional'

  const content = (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="inline-flex items-center rounded-md bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700">
          {view.typeLabel}
        </span>
        <span
          className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${
            isProvisional
              ? 'bg-amber-50 text-amber-800 border border-amber-200/60'
              : 'bg-emerald-50 text-emerald-700 border border-emerald-200/60'
          }`}
        >
          {view.status.label}
        </span>
      </div>
      <div role="heading" aria-level={2} className="mt-3.5 h-20 overflow-hidden text-sm font-semibold leading-6 text-slate-900 group-hover:text-indigo-950">
        <QuestionContent text={view.stemPreview} className="break-words" />
      </div>
      <div className="mt-3.5 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5 text-xs text-slate-500">
        <span className="font-medium text-slate-700">{view.numberLabel}</span>
        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">{view.paperCountLabel}</span>
      </div>
    </>
  )

  if (selecting) {
    return (
      <label
        className={`card-elevated flex min-w-0 items-start gap-3 rounded-xl border p-4 transition-all focus-within:ring-2 focus-within:ring-indigo-400 ${
          selected
            ? 'border-indigo-400 bg-indigo-50/20 ring-2 ring-indigo-200/50'
            : 'border-slate-200/80 bg-white hover:border-slate-300'
        } ${disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}
      >
        <input
          type="checkbox"
          checked={selected}
          disabled={disabled}
          onChange={onToggle}
          className="mt-1 size-4 shrink-0 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
          aria-label={`选择题目 ${question.question_number}`}
        />
        <div className="min-w-0 flex-1">{content}</div>
      </label>
    )
  }

  return (
    <article className="card-elevated group flex min-w-0 flex-col overflow-hidden rounded-xl border border-slate-200/80 bg-white transition-all duration-200 hover:-translate-y-0.5 hover:border-indigo-200 hover:shadow-md">
      <Link
        href={`/questions/${view.id}`}
        aria-disabled={disabled || undefined}
        tabIndex={disabled ? -1 : undefined}
        onClick={(event) => { if (disabled) event.preventDefault() }}
        className="block flex-1 p-4.5 focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-indigo-500"
      >
        {content}
      </Link>
      {onDelete ? (
        <div className="flex justify-end border-t border-slate-100 px-4 py-2">
          <button
            type="button"
            disabled={disabled}
            onClick={onDelete}
            aria-label={`删除题目 ${question.question_number}`}
            className="rounded-lg px-2.5 py-1 text-xs font-medium text-rose-600 transition-colors hover:bg-rose-50 hover:text-rose-700 disabled:opacity-50"
          >
            删除题目
          </button>
        </div>
      ) : null}
    </article>
  )
}
