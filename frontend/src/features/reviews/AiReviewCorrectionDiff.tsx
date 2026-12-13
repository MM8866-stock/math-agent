'use client'

/** 只读修复审计展示：沿用题目公式渲染，单栏按需展开差异与原文，不解释审核结论。 */

import { memo, useMemo } from 'react'
import { InlineMath } from 'react-katex'

import { QuestionContent } from '@/components/QuestionContent'

import { shortFieldLabel } from './aiReviewLabels'
import {
  correctionDiffParts,
  correctionTextSegments,
  correctionTextUnits,
  detectDuplicateStem,
  type CorrectionDiffPart,
  type DuplicateStemMatch,
} from './correction-comparison'

/** 公式清单存的是裸 LaTeX，正文则保留其已有分隔符。 */
function formulaText(value: string): string {
  return /\$|\\[[(]/.test(value) ? value : `$${value}$`
}

/** 仅补齐当前差异的跨行美元渲染；普通内容继续沿用 QuestionContent，不改写原始字符串。 */
export function CorrectionContent({ text, className = '' }: { text: string; className?: string }) {
  const segments = correctionTextSegments(text)
  if (!segments.some((segment) => segment.kind === 'math' && segment.multilineDollar)) return <QuestionContent text={text} className={className} />
  return <div className={`min-w-0 whitespace-pre-wrap ${className}`}>{segments.map((segment, index) => segment.kind === 'math' && segment.multilineDollar
    ? <InlineMath key={index} math={segment.source} renderError={() => <code>{segment.value}</code>} />
    : <QuestionContent key={index} text={segment.value} className="inline" />)}</div>
}

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function items(value: unknown, key: string): unknown[] | null {
  const entries = Array.isArray(value) ? value : record(value)?.[key]
  return Array.isArray(entries) ? entries : null
}

function empty(value: unknown): boolean {
  return value === null || value === '' || (Array.isArray(value) && value.length === 0)
}

/** 不序列化未知对象，尤其不把资产引用或路径作为审核正文显示。 */
export function readableCorrectionValue(field: string, value: unknown): string {
  if (empty(value)) return '（清空）'
  if (field === 'options_json') {
    const options = items(value, 'options')
    if (!options) return '（旧选项格式，无法逐项展示）'
    if (!options.length) return '（清空）'
    return options.map((option, index) => {
      if (typeof option === 'string') return `选项条目${index + 1}（无标签）：${option || '（空文本）'}`
      const entry = record(option)
      const label = typeof entry?.label === 'string' ? entry.label : typeof entry?.key === 'string' ? entry.key : ''
      const optionText = typeof entry?.text === 'string' ? entry.text || '（空文本）' : '（未提供可读文本）'
      return `${label || `选项条目${index + 1}（无标签）`}：${optionText}`
    }).join('\n')
  }
  if (field === 'formulas') {
    const formulas = items(value, 'items')
    if (!formulas) return '（旧公式格式，无法逐项展示）'
    if (!formulas.length) return '（清空）'
    return formulas.map((formula, index) => `公式${index + 1}：${typeof formula === 'string' ? formulaText(formula) : '（未提供可读公式）'}`).join('\n')
  }
  return typeof value === 'string' ? value : '（未提供可读文本）'
}

function excerpt(parts: CorrectionDiffPart[], index: number, compact: boolean, side: 'before' | 'after'): string {
  const original = parts[index]
  const value = side === 'after' && original.kind === 'same' ? original.next ?? original.value : original.value
  if (!compact) return value
  const chars = correctionTextUnits(value)
  if (original.kind !== 'same') return chars.length > 160 ? `${chars.slice(0, 80).join('')}…${chars.slice(-80).join('')}` : value
  if (chars.length <= 64) return value
  if (index === 0) return `…${chars.slice(-32).join('')}`
  if (index === parts.length - 1) return `${chars.slice(0, 32).join('')}…`
  return `${chars.slice(0, 32).join('')}…${chars.slice(-32).join('')}`
}

function figureRole(value: Record<string, unknown> | undefined): string {
  if (!value) return '未提供归属'
  if (value.role === 'solution') return '解析'
  if (value.role === 'stem') return typeof value.option_label === 'string' && value.option_label ? `选项${value.option_label}` : '题干'
  return '未关联'
}

/** 只消费公开 figure_id/role/option_label；不展示 figure_id 或任何资产字段。 */
function figureValues(before: unknown, after: unknown) {
  const parse = (value: unknown) => Array.isArray(value) ? value.flatMap((item) => {
    const entry = record(item)
    return entry && typeof entry.figure_id === 'string' ? [entry] : []
  }) : []
  const left = parse(before)
  const right = parse(after)
  const ids = [...new Set([...left, ...right].map((item) => item.figure_id))]
  const entries = ids.map((id, index) => {
    const previous = left.find((item) => item.figure_id === id)
    const next = right.find((item) => item.figure_id === id)
    return {
      label: `配图${index + 1}`,
      before: figureRole(previous),
      after: figureRole(next),
    }
  })
  return {
    before: entries.map((item) => `${item.label}：${item.before}`).join('\n') || '（无可读配图归属）',
    after: entries.map((item) => `${item.label}：${item.after}`).join('\n') || '（无可读配图归属）',
    changes: entries.filter((item) => item.before !== item.after),
  }
}

function changeSummary({
  field,
  beforeEmpty,
  afterEmpty,
  duplicateStem,
  figures,
  parts,
  hasChanges,
}: {
  field: string
  beforeEmpty: boolean
  afterEmpty: boolean
  duplicateStem: DuplicateStemMatch | null
  figures: ReturnType<typeof figureValues> | null
  parts: CorrectionDiffPart[] | null
  hasChanges: boolean
}): string {
  if (duplicateStem) return '删除重复题干 · 2 份 → 1 份'
  if (field === 'figures') {
    if (!figures?.changes.length) return '配图归属无变化'
    return `调整 ${figures.changes.length} 处配图归属`
  }
  if (beforeEmpty && !afterEmpty) return '补充原文内容'
  if (!beforeEmpty && afterEmpty) return '清空原内容'
  if (!parts) return '改动较多，请展开核对'
  if (!hasChanges) return '仅公式或排版格式调整'

  let removedHunks = 0
  let addedHunks = 0
  let totalHunks = 0
  let inHunk = false
  let hunkHasRemoved = false
  let hunkHasAdded = false
  const flush = () => {
    if (!inHunk) return
    totalHunks++
    if (hunkHasRemoved) removedHunks++
    if (hunkHasAdded) addedHunks++
    inHunk = false
    hunkHasRemoved = false
    hunkHasAdded = false
  }
  for (const part of parts) {
    if (part.kind === 'same') {
      flush()
    } else {
      inHunk = true
      if (part.kind === 'removed') hunkHasRemoved = true
      else hunkHasAdded = true
    }
  }
  flush()

  if (removedHunks > 0 && addedHunks === 0) return `删除 ${totalHunks} 处内容`
  if (addedHunks > 0 && removedHunks === 0) return `新增 ${totalHunks} 处内容`
  return `修改 ${totalHunks} 处内容`
}

const MATH_CONTENT_CLASS = 'break-words leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto'

export const AiReviewCorrectionDiff = memo(function AiReviewCorrectionDiff({
  field,
  before,
  after,
  historical = false,
  reason = '',
  evidence = '',
}: {
  field: string
  before: unknown
  after: unknown
  historical?: boolean
  reason?: string
  evidence?: string
}) {
  const { figures, previous, next, parts, compact, hasChanges, duplicateStem, summary } = useMemo(() => {
    const nextFigures = field === 'figures' ? figureValues(before, after) : null
    const prevText = nextFigures?.before ?? readableCorrectionValue(field, before)
    const nextText = nextFigures?.after ?? readableCorrectionValue(field, after)
    const dupStem = !nextFigures && !empty(before) && !empty(after)
      ? detectDuplicateStem(field, prevText, nextText)
      : null
    const diffParts = dupStem || nextFigures ? null : correctionDiffParts(prevText, nextText)
    const changed = Boolean(diffParts?.some((part) => part.kind !== 'same'))
    return {
      figures: nextFigures,
      previous: prevText,
      next: nextText,
      parts: diffParts,
      compact: prevText.length > 160 || nextText.length > 160,
      hasChanges: changed,
      duplicateStem: dupStem,
      summary: changeSummary({
        field,
        beforeEmpty: empty(before),
        afterEmpty: empty(after),
        duplicateStem: dupStem,
        figures: nextFigures,
        parts: diffParts,
        hasChanges: changed,
      }),
    }
  }, [field, before, after])

  const label = shortFieldLabel(field)
  const beforeLabel = historical ? '当时修改前' : '修改前'
  const afterLabel = historical ? '当时修改后' : '修改后'

  return (
    <div className="min-w-0 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-slate-900">{label}</span>
        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-700">{summary}</span>
      </div>
      {reason ? <p className="whitespace-pre-wrap break-words text-xs text-slate-700">原因：{reason}</p> : null}

      <div className="space-y-1.5">
        <details className="rounded border border-slate-200 bg-slate-50/60 px-2.5 py-1.5 text-xs">
          <summary className="cursor-pointer font-medium text-slate-800">查看具体改动</summary>
          <div className="mt-2 space-y-2">
            {duplicateStem ? (
              <div className="space-y-2">
                <div>
                  <p className="mb-1 text-xs font-medium text-slate-700">保留题干</p>
                  <div className="rounded border border-slate-200 bg-white p-2">
                    <CorrectionContent text={duplicateStem.kept} className={MATH_CONTENT_CLASS} />
                  </div>
                </div>
                <details className="rounded border border-rose-200 bg-rose-50/40 p-2">
                  <summary className="cursor-pointer font-medium text-rose-900">查看删除的重复段</summary>
                  <div className="mt-2">
                    <CorrectionContent text={duplicateStem.deleted} className={`${MATH_CONTENT_CLASS} text-rose-950`} />
                  </div>
                </details>
              </div>
            ) : figures ? (
              figures.changes.length ? (
                <ul aria-label="配图归属变化" className="space-y-1 text-xs">
                  {figures.changes.map((item) => (
                    <li key={item.label}>
                      {item.label}：<del className="rounded bg-rose-100 px-0.5 text-rose-950 no-underline">{item.before}</del> → <ins className="rounded bg-emerald-100 px-0.5 text-emerald-950 no-underline">{item.after}</ins>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-xs text-slate-600">配图归属无变化。</p>
              )
            ) : !parts ? (
              <p className="text-xs text-amber-800">内容变化较大，无法可靠逐处对齐，请查看修改前后原文。</p>
            ) : !hasChanges ? (
              <p className="text-xs text-slate-600">无文字或数学符号变化，仅有公式或排版格式调整。</p>
            ) : (
              <div data-diff-view="unified" className={`whitespace-pre-wrap rounded border border-slate-200 bg-white p-2 font-sans text-xs ${MATH_CONTENT_CLASS}`}>
                {parts.map((part, index) => {
                  const slice = excerpt(parts, index, compact, part.kind === 'removed' ? 'before' : 'after')
                  if (!slice) return null
                  const content = <CorrectionContent text={slice} className="inline" />
                  if (part.kind === 'removed') {
                    return <div key={index} className="inline rounded bg-rose-100 text-rose-950"><del className="no-underline">{content}</del></div>
                  }
                  if (part.kind === 'added') {
                    return <div key={index} className="inline rounded bg-emerald-100 text-emerald-950"><ins className="no-underline">{content}</ins></div>
                  }
                  return <div key={index} className="inline">{content}</div>
                })}
              </div>
            )}
            {evidence ? <p className="whitespace-pre-wrap break-words text-xs text-slate-600">原图依据：{evidence}</p> : null}
          </div>
        </details>

        <details className="rounded border border-slate-200 bg-slate-50/60 px-2.5 py-1.5 text-xs">
          <summary className="cursor-pointer font-medium text-slate-800">查看修改前后原文</summary>
          <div className="mt-2 space-y-2">
            <div>
              <p className="mb-1 text-xs font-medium text-slate-700">{beforeLabel}</p>
              <div className="rounded border border-slate-200 bg-white p-2">
                <CorrectionContent text={previous} className={MATH_CONTENT_CLASS} />
              </div>
            </div>
            <div>
              <p className="mb-1 text-xs font-medium text-slate-700">{afterLabel}</p>
              <div className="rounded border border-slate-200 bg-white p-2">
                <CorrectionContent text={next} className={MATH_CONTENT_CLASS} />
              </div>
            </div>
          </div>
        </details>
      </div>
    </div>
  )
})
