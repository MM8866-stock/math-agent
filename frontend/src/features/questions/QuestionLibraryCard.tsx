// 模块职责：前端业务功能模块（frontend/src/features/questions/QuestionLibraryCard.tsx）。
/**
 * 模块职责：题目库的卡片视图，含选题勾选与删除入口。
 */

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

/** 渲染单张题目卡片：展示摘要与状态，选择模式下可勾选。 */
export function QuestionLibraryCard({
  question,
  selecting,
  selected,
  disabled,
  onToggle,
  onDelete,
}: QuestionLibraryCardProps) {
  const view = toQuestionView(question)
  const content = (
    <>
      <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
        <span className="rounded-full bg-slate-100 px-2 py-1 text-slate-700">{view.typeLabel}</span>
        <span>{view.status.label}</span>
      </div>
      <div role="heading" aria-level={2} className="mt-3 h-20 overflow-hidden text-sm font-semibold leading-6 text-slate-950">
        <QuestionContent text={view.stemPreview} className="break-words" />
      </div>
      <div className="mt-3 flex flex-wrap justify-between gap-2 text-xs text-slate-500">
        <span>{view.numberLabel}</span>
        <span>{view.paperCountLabel}</span>
      </div>
    </>
  )

  if (selecting) {
    return (
      <label
        className={`flex min-w-0 items-start gap-3 rounded-xl border bg-white p-4 focus-within:ring-2 focus-within:ring-slate-400 ${selected ? 'border-sky-400 ring-1 ring-sky-200' : 'border-slate-200 hover:border-slate-400'} ${disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}
      >
        <input
          type="checkbox"
          checked={selected}
          disabled={disabled}
          onChange={onToggle}
          className="mt-1 size-4 shrink-0 accent-slate-900"
          aria-label={`选择题目 ${question.question_number}`}
        />
        <div className="min-w-0 flex-1">{content}</div>
      </label>
    )
  }

  return (
    <article className="flex min-w-0 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white hover:border-slate-400 hover:shadow-sm">
      <Link
        href={`/questions/${view.id}`}
        aria-disabled={disabled || undefined}
        tabIndex={disabled ? -1 : undefined}
        onClick={(event) => { if (disabled) event.preventDefault() }}
        className="block flex-1 p-4 focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-slate-500"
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
            className="rounded-md px-2 py-1 text-xs font-medium text-red-700 hover:bg-red-50 disabled:opacity-50"
          >
            删除题目
          </button>
        </div>
      ) : null}
    </article>
  )
}
