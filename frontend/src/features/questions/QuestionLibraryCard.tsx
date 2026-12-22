/** 仿组卷网题目库卡片视图：展示年份、精确区属、年级、来源试卷与常用操作。 */

'use client'

import { Check, Copy } from 'lucide-react'
import Link from 'next/link'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

import { QuestionContent } from '@/components/QuestionContent'
import { EnglishGroupPreview, EnglishReadingPassageBadge } from '@/components/EnglishGroupContent'
import type { QuestionDto } from '@/lib/api'
import { resolveEnglishGroup } from '@/lib/english-group'
import { isEnglishSubject, normalizeEnglishReadingPassage, subjectLabel, subjectQuestionTypeLabel, supportsAiSolution, supportsMathTextbook } from '@/lib/subjects'
import { toQuestionView, type QuestionSourceView } from '@/lib/view-models/questions'
import type { StatusTone } from '@/lib/view-models/status'
import { processingLabel } from '@/lib/view-models/question-processing'

export const QUESTION_LIST_COLUMNS = 'xl:grid-cols-[minmax(0,2.2fr)_7rem_minmax(0,1.2fr)_6.5rem_9rem_7.5rem]'

const statusClasses: Record<StatusTone, string> = {
  neutral: 'border-slate-200 bg-slate-50 text-slate-600',
  info: 'border-blue-200/60 bg-blue-50 text-blue-700',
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
  bankQuery?: string
}

export function QuestionLibraryCard({
  question,
  selecting,
  selected,
  disabled,
  onToggle,
  onDelete,
  bankQuery,
}: QuestionLibraryCardProps) {
  const [copied, setCopied] = useState(false)
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const view = toQuestionView(question)
  const subjectText = subjectLabel(question.subject, '')
  const showProcessing = supportsAiSolution(question.subject)
  const showTextbook = supportsMathTextbook(question.subject)
  const primarySource = view.sources[0]
  const detailHref = `/questions/${view.id}${bankQuery ? `?${new URLSearchParams({ bank: bankQuery })}` : ''}`

  useEffect(() => () => {
    if (copyTimer.current) clearTimeout(copyTimer.current)
  }, [])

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

  const metaTags = [
    primarySource?.examYear != null ? `${primarySource.examYear}年` : null,
    primarySource?.region ?? null,
    primarySource?.school ?? null,
    primarySource?.grade ? `${primarySource.grade}${primarySource.semester || ''}` : question.grade,
    primarySource?.examType ?? null,
  ].filter((item): item is string => Boolean(item))

  const readingPassage = isEnglishSubject(question.subject)
    ? normalizeEnglishReadingPassage(question.english_question_kind, question.english_reading_passage)
    : null
  const englishGroup = resolveEnglishGroup({
    kind: question.english_question_kind,
    group: question.english_group,
    stemText: question.stem_text,
  })

  const stem = (
    <div
      role="heading"
      aria-level={2}
      className="max-h-32 min-w-0 overflow-hidden text-sm font-medium leading-6 text-slate-900 [overflow-wrap:anywhere]"
    >
      {englishGroup ? (
        <EnglishGroupPreview kind={englishGroup.kind} group={englishGroup.group} />
      ) : (
        <QuestionContent text={view.stemPreview} className="min-w-0 break-words" />
      )}
    </div>
  )

  return (
    <article
      className={`min-w-0 px-5 py-4 transition-colors ${
        selected ? 'bg-blue-50/50' : 'bg-white hover:bg-blue-50/20'
      }`}
    >
      <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-1.5">
          {subjectText ? (
            <span className="rounded bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700">
              {subjectText}
            </span>
          ) : null}
          <span className="rounded bg-blue-50 px-2 py-0.5 font-medium text-blue-700">
            {subjectQuestionTypeLabel(question.subject, question.question_type, view.typeLabel, question.english_question_kind)}
          </span>
          {readingPassage ? <EnglishReadingPassageBadge passage={readingPassage} compact /> : null}
          {metaTags.map((tag) => (
            <span key={tag} className="rounded bg-slate-100 px-2 py-0.5 font-medium text-slate-700">
              {tag}
            </span>
          ))}
          <span className={`rounded-full border px-2 py-0.5 font-medium ${statusClasses[view.status.tone]}`}>
            {view.status.label}
          </span>
          {showProcessing ? (
            <span className="rounded-full border border-slate-200 px-2 py-0.5 text-slate-600">
              初加工：{processingLabel(question.processing_status || 'pending')}
            </span>
          ) : null}
          <TextPresenceBadge label="答案" hasText={question.has_answer_text} />
          <TextPresenceBadge label="解析" hasText={question.has_solution_text} />
        </div>
        <div className="flex items-center gap-3 text-slate-400">
          <span>{view.paperCountLabel}</span>
          <span className="whitespace-nowrap tabular-nums">{view.createdAtLabel}</span>
        </div>
      </div>

      <div className="min-w-0">
        {selecting ? (
          <label className={`flex min-w-0 items-start gap-3 ${disabled ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
            <input
              type="checkbox"
              checked={selected}
              disabled={disabled}
              onChange={onToggle}
              aria-label={`选择题目 ${question.question_number}`}
              className="mt-1 size-4 shrink-0 rounded border-slate-300 text-blue-600 focus:ring-blue-500 disabled:opacity-50"
            />
            <span className="min-w-0 flex-1">{stem}</span>
          </label>
        ) : (
          <Link
            href={detailHref}
            aria-disabled={disabled || undefined}
            tabIndex={disabled ? -1 : undefined}
            onClick={(event) => {
              if (disabled) event.preventDefault()
            }}
            className="block min-w-0 rounded-md focus-visible:outline-2 focus-visible:outline-blue-500 aria-disabled:opacity-50"
          >
            {stem}
          </Link>
        )}
        {showTextbook && question.textbook?.state === 'linked' && (
          <p className="mt-1 text-xs text-slate-700">
            {question.textbook.source === 'ai' ? 'AI 关联' : '教材关联'}：
            {Array.from(new Set(question.textbook.links.map((link) => link.display_path.at(-1)))).join('、')}
          </p>
        )}
        {showTextbook && question.textbook?.state === 'skipped' && <p className="mt-1 text-xs text-slate-500">暂不关联教材</p>}
      </div>

      <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-2.5 text-xs">
        <div className="min-w-0 flex-1">
          {view.sources.length ? (
            <>
              <SourceSummary source={view.sources[0]} />
              {view.sources.length > 1 ? (
                <details className="mt-1">
                  <summary className="cursor-pointer rounded text-xs leading-5 text-blue-600 focus-visible:outline-2 focus-visible:outline-blue-500">
                    另有 {view.sources.length - 1} 个来源
                  </summary>
                  <ul className="mt-1.5 space-y-1">
                    {view.sources.slice(1).map((source) => (
                      <li key={source.paperId}>
                        <SourceSummary source={source} />
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </>
          ) : (
            <p className="text-slate-400">{view.sourceFallback}</p>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {!selecting ? (
            <>
              <Link
                href={detailHref}
                aria-disabled={disabled || undefined}
                tabIndex={disabled ? -1 : undefined}
                onClick={(event) => {
                  if (disabled) event.preventDefault()
                }}
                className="rounded-md border border-slate-200 px-2.5 py-1 font-medium text-blue-700 transition-colors hover:border-blue-300 hover:bg-blue-50 aria-disabled:opacity-50"
              >
                查看详情
              </Link>
              <button
                type="button"
                disabled={disabled}
                onClick={handleCopyStem}
                aria-label={`复制题目 ${question.question_number} 题干`}
                title="复制题干 Markdown/LaTeX"
                className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-slate-600 transition-colors hover:bg-slate-100 disabled:opacity-50"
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
                  className="rounded-md px-2 py-1 font-medium text-rose-600 transition-colors hover:bg-rose-50 disabled:opacity-50"
                >
                  删除
                </button>
              ) : null}
            </>
          ) : (
            <span className="text-slate-400">{selected ? '已选' : '未选'}</span>
          )}
        </div>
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
  const details = [
    source.examYear != null ? `${source.examYear}年` : null,
    source.region,
    source.school,
    source.examType,
  ].filter((part): part is string => Boolean(part))

  return (
    <p className="min-w-0 break-words leading-5 text-slate-600 [overflow-wrap:anywhere]">
      <span className="text-slate-400">来源：</span>
      <Link href={`/papers/${source.paperId}`} className="hover:text-blue-600 hover:underline">
        {source.paperTitle}
      </Link>
      {details.length ? (
        <span className="ml-2 text-slate-400">（{details.join(' · ')}）</span>
      ) : null}
    </p>
  )
}
