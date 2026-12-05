/** 题目库行式视图，保留原组件导出及选题、公式摘要、复制和删除接口。 */

'use client'

import { Check, Copy } from 'lucide-react'
import Link from 'next/link'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

import { QuestionContent } from '@/components/QuestionContent'
import type { QuestionDto } from '@/lib/api'
import { toQuestionView, type QuestionSourceView } from '@/lib/view-models/questions'
import type { StatusTone } from '@/lib/view-models/status'
import { processingLabel } from '@/lib/view-models/question-processing'

export const QUESTION_LIST_COLUMNS = 'xl:grid-cols-[minmax(0,2.2fr)_7rem_minmax(0,1.2fr)_6.5rem_9rem_7.5rem]'

const statusClasses: Record<StatusTone, string> = {
  neutral: 'border-slate-200 bg-slate-50 text-slate-600',
  info: 'border-indigo-200/60 bg-indigo-50 text-indigo-700',
  success: 'border-emerald-200/60 bg-emerald-50 text-emerald-700',
  warning: 'border-amber-200/60 bg-amber-50 text-amber-800',
  danger: 'border-rose-200/60 bg-rose-50 text-rose-700',
}

interface QuestionLibraryCardProps {
  question: QuestionDto
  selecting: boolean
  selected: boolean
  disabled: boolean
  onToggle: () => void
  onDelete?: () => void
}

export function QuestionLibraryCard({ question, selecting, selected, disabled, onToggle, onDelete }: QuestionLibraryCardProps) {
  const [copied, setCopied] = useState(false)
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const view = toQuestionView(question)

  useEffect(() => () => { if (copyTimer.current) clearTimeout(copyTimer.current) }, [])

  const handleCopyStem = async () => {
    if (disabled) return
    try {
      await navigator.clipboard.writeText(question.stem_text || '')
      setCopied(true)
      toast.success('题干已复制到剪贴板')
      if (copyTimer.current) clearTimeout(copyTimer.current)
      copyTimer.current = setTimeout(() => setCopied(false), 2000)
    } catch {
      toast.error('复制失败，请检查浏览器权限')
    }
  }

  const stem = (
    <div role="heading" aria-level={2} className="max-h-24 min-w-0 overflow-hidden text-sm font-semibold leading-6 text-slate-900 [overflow-wrap:anywhere]">
      <QuestionContent text={view.stemPreview} className="min-w-0 break-words" />
    </div>
  )

  return (
    <article className={`grid min-w-0 gap-x-4 gap-y-3 px-4 py-4 transition-colors sm:grid-cols-2 ${QUESTION_LIST_COLUMNS} ${selected ? 'bg-indigo-50/50' : 'bg-white hover:bg-slate-50/70'}`}>
      <div className="min-w-0 sm:col-span-2 xl:col-span-1">
        {selecting ? (
          <label className={`flex min-w-0 items-start gap-3 ${disabled ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
            <input
              type="checkbox"
              checked={selected}
              disabled={disabled}
              onChange={onToggle}
              aria-label={`选择题目 ${question.question_number}`}
              className="mt-1 size-4 shrink-0 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500 disabled:opacity-50"
            />
            <span className="min-w-0 flex-1">{stem}</span>
          </label>
        ) : (
          <Link
            href={`/questions/${view.id}`}
            aria-disabled={disabled || undefined}
            tabIndex={disabled ? -1 : undefined}
            onClick={(event) => { if (disabled) event.preventDefault() }}
            className="block min-w-0 rounded-md focus-visible:outline-2 focus-visible:outline-indigo-500 aria-disabled:opacity-50"
          >
            {stem}
            <span className="mt-1 inline-block text-xs font-normal text-indigo-700">查看详情</span>
          </Link>
        )}
      </div>
      <div className="flex min-w-0 flex-wrap content-start items-start gap-1.5 xl:flex-col">
        <span className="rounded-md bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700">{view.typeLabel}</span>
        <span className={`rounded-full border px-2 py-0.5 text-xs font-medium ${statusClasses[view.status.tone]}`}>{view.status.label}</span>
        <span className="rounded-full border border-slate-200 px-2 py-0.5 text-xs text-slate-600">初加工：{processingLabel(question.processing_status || 'pending')}</span>
        <TextPresenceBadge label="答案" hasText={question.has_answer_text} />
        <TextPresenceBadge label="解析" hasText={question.has_solution_text} />
      </div>
      <div className="min-w-0 text-xs">
        <p className="mb-1 text-slate-500 xl:hidden">来源</p>
        {view.sources.length ? (
          <>
            <SourceSummary source={view.sources[0]} />
            {view.sources.length > 1 ? (
              <details className="mt-1.5">
                <summary className="cursor-pointer rounded text-xs leading-5 text-indigo-700 focus-visible:outline-2 focus-visible:outline-indigo-500">另有 {view.sources.length - 1} 个来源</summary>
                <ul className="mt-2 space-y-2">
                  {view.sources.slice(1).map((source) => <li key={source.paperId}><SourceSummary source={source} /></li>)}
                </ul>
              </details>
            ) : null}
          </>
        ) : <p className="leading-5 text-slate-500">{view.sourceFallback}</p>}
      </div>
      <p className="text-xs leading-6 text-slate-600">{view.paperCountLabel}</p>
      <p className="text-xs leading-6 text-slate-600">
        <span className="mr-2 text-slate-500 xl:hidden">入库时间</span>
        <span className="whitespace-nowrap tabular-nums">{view.createdAtLabel}</span>
      </p>
      <div className="flex flex-wrap items-start gap-1 xl:flex-col">
        {!selecting ? (
          <>
            <button
              type="button"
              disabled={disabled}
              onClick={handleCopyStem}
              aria-label={`复制题目 ${question.question_number} 题干`}
              title="复制题干 Markdown/LaTeX"
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-slate-600 transition-colors hover:bg-slate-100 disabled:opacity-50"
            >
              {copied ? <Check className="size-3.5 text-emerald-600" /> : <Copy className="size-3.5" />}
              <span>{copied ? '已复制' : '复制题干'}</span>
            </button>
            {onDelete ? (
              <button
                type="button"
                disabled={disabled}
                onClick={onDelete}
                aria-label={`删除题目 ${question.question_number}`}
                className="rounded-md px-2 py-1 text-xs font-medium text-rose-600 transition-colors hover:bg-rose-50 disabled:opacity-50"
              >
                删除题目
              </button>
            ) : null}
          </>
        ) : <span className="text-xs leading-6 text-slate-400">{selected ? '已选' : '未选'}</span>}
      </div>
    </article>
  )
}

function TextPresenceBadge({ label, hasText }: { label: '答案' | '解析'; hasText: boolean | undefined }) {
  if (typeof hasText !== 'boolean') return null
  return (
    <span className={`rounded-full border px-2 py-0.5 text-xs ${statusClasses[hasText ? 'success' : 'neutral']}`}>
      {label}：{hasText ? '有正文' : '无正文'}
    </span>
  )
}

function SourceSummary({ source }: { source: QuestionSourceView }) {
  return (
    <p className="min-w-0 break-words leading-5 text-slate-600 [overflow-wrap:anywhere]">{source.paperTitle}</p>
  )
}
