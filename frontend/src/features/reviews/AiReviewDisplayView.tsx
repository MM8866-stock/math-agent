'use client'

/** AI 审核固定模板展示组件：消费服务端 display 契约，单栏白底、固定分区与确定性差异。 */

import { Fragment, memo, useMemo, useState, type ReactNode } from 'react'
import { InlineMath } from 'react-katex'

import type { AiReviewDto, ReviewContextDto } from '@/lib/api'
import {
  isAiReviewDisplay,
  type AiReviewDisplay,
  type AiReviewDisplayItem,
} from '@/lib/api/ai-review-display'

import { CorrectionContent, readableCorrectionValue } from './AiReviewCorrectionDiff'
import { DisplayFigureAssignmentView, DisplayFigureExclusionView } from './AiReviewDisplayFigure'
import {
  classifyDisplayItems,
  detectSolutionRegenerationFlag,
  extractTechnicalDiagnostics,
  formatDisplayItemHeading,
  resolveDisplayHeader,
  resolveFailureReasonLabel,
  type AiReviewSourceLocateResult,
  type DisplayTone,
} from './aiReviewDisplayModel'
import {
  correctionDiffParts,
  correctionTextSegments,
  correctionTextUnits,
  detectDuplicateStem,
  flatMathDiffParts,
  isLargeReplacement,
  type CorrectionDiffPart,
  type DuplicateStemMatch,
  type FlatMathDiffPart,
} from './correction-comparison'

const MATH_CONTENT_CLASS = 'break-words leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto'

const TONE_PILL: Record<DisplayTone, string> = {
  emerald: 'border-emerald-200 bg-emerald-50 text-emerald-800',
  amber: 'border-amber-200 bg-amber-50 text-amber-800',
  rose: 'border-rose-200 bg-rose-50 text-rose-800',
  slate: 'border-slate-200 bg-slate-50 text-slate-700',
}

function isEmptyValue(value: unknown): boolean {
  return value === null || value === undefined || value === '' || (Array.isArray(value) && value.length === 0)
}

function excerptSlice(parts: CorrectionDiffPart[], index: number, compact: boolean, side: 'before' | 'after'): string {
  const original = parts[index]
  const value = side === 'after' && original.kind === 'same' ? original.next ?? original.value : original.value
  if (!compact) return value
  const units = correctionTextUnits(value)
  if (original.kind !== 'same') return units.length > 160 ? `${units.slice(0, 80).join('')}…${units.slice(-80).join('')}` : value
  if (units.length <= 64) return value
  if (index === 0) return `…${units.slice(-32).join('')}`
  if (index === parts.length - 1) return `${units.slice(0, 32).join('')}…`
  return `${units.slice(0, 32).join('')}…${units.slice(-32).join('')}`
}

function singleMathSource(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  const segments = correctionTextSegments(trimmed)
  if (segments.length !== 1 || segments[0].kind !== 'math') return null
  return segments[0].source
}

type InlineToken =
  | { kind: 'text'; diff: CorrectionDiffPart['kind']; value: string }
  | { kind: 'math-parts'; parts: FlatMathDiffPart[] }

function buildInlineDisplayTokens(
  parts: CorrectionDiffPart[],
  compact: boolean,
): { tokens: InlineToken[]; hasComplexMathChange: boolean } {
  const tokens: InlineToken[] = []
  let hasComplexMathChange = false

  for (let index = 0; index < parts.length; index++) {
    const current = parts[index]
    const next = parts[index + 1]
    const afterNext = parts[index + 2]

    if (current.kind === 'removed' && next?.kind === 'added') {
      const leftMath = singleMathSource(current.value)
      const rightMath = singleMathSource(next.value)
      if (leftMath !== null && rightMath !== null) {
        const refined = flatMathDiffParts(leftMath, rightMath)
        if (refined) {
          tokens.push({ kind: 'math-parts', parts: refined })
          index += 1
          continue
        }
        hasComplexMathChange = true
      }
    }

    if (
      current.kind === 'removed'
      && next?.kind === 'same' && !next.value && /^\s+$/.test(next.next ?? '')
      && afterNext?.kind === 'added'
    ) {
      const leftMath = singleMathSource(current.value)
      const rightMath = singleMathSource(afterNext.value)
      if (leftMath !== null && rightMath !== null) {
        const refined = flatMathDiffParts(leftMath, rightMath)
        if (refined) {
          if (next.next) tokens.push({ kind: 'text', diff: 'same', value: next.next })
          tokens.push({ kind: 'math-parts', parts: refined })
          index += 2
          continue
        }
        hasComplexMathChange = true
      }
    }

    const slice = excerptSlice(parts, index, compact, current.kind === 'removed' ? 'before' : 'after')
    if (slice) tokens.push({ kind: 'text', diff: current.kind, value: slice })
  }

  return { tokens, hasComplexMathChange }
}

/** 仅在展开后渲染主体，避免折叠状态的配图缩略图提前发起请求。 */
function LazyDisclosure({
  summary,
  defaultOpen = false,
  lazy = true,
  className = '',
  summaryClassName = '',
  children,
}: {
  summary: ReactNode
  defaultOpen?: boolean
  lazy?: boolean
  className?: string
  summaryClassName?: string
  children: ReactNode
}) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <details
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
      className={className}
    >
      <summary
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault()
            setOpen((current) => !current)
          }
        }}
        className={`cursor-pointer select-none focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${summaryClassName}`}
      >
        {summary}
      </summary>
      {!lazy || open ? children : null}
    </details>
  )
}

function LocateSourceAction({
  imageIds,
  field,
  onLocateSource,
  label = '对照原图',
}: {
  imageIds: string[]
  field?: string
  onLocateSource?: (request: { imageIds: string[]; field?: string }) => AiReviewSourceLocateResult | void
  label?: string
}) {
  const [feedback, setFeedback] = useState<AiReviewSourceLocateResult | null>(null)

  const handleClick = () => {
    if (!onLocateSource) {
      setFeedback({ ok: false, message: '当前页面未提供原图对照入口，请在审题工作台查看原图。' })
      return
    }
    const result = onLocateSource({ imageIds, field })
    if (result) {
      setFeedback(result)
    } else {
      setFeedback({ ok: true, message: '已定位到原图对照区。' })
    }
  }

  return (
    <div className="inline-flex flex-wrap items-center gap-2">
      <button
        type="button"
        onClick={handleClick}
        className="rounded border border-slate-300 bg-white px-2 py-0.5 text-xs font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
      >
        {label}
      </button>
      {feedback ? (
        <span
          role="status"
          aria-live="polite"
          className={`text-xs ${feedback.ok ? 'text-slate-600' : 'text-amber-800'}`}
        >
          {feedback.message}
        </span>
      ) : null}
    </div>
  )
}

function CollapsedEvidence({ evidence }: { evidence?: AiReviewDisplayItem['evidence'] }) {
  if (!evidence) return null
  const observation = evidence.observation.trim()
  const imageIds = evidence.image_ids.map((id) => id.trim()).filter(Boolean)
  if (!observation && !imageIds.length) return null

  return (
    <LazyDisclosure
      lazy={false}
      className="text-xs text-slate-600"
      summaryClassName="font-medium text-slate-700 hover:text-slate-900"
      summary="查看原图依据"
    >
      <div className="mt-1.5 space-y-1 rounded border border-slate-200 bg-slate-50/60 p-2 text-xs text-slate-700">
        {observation ? <p className="whitespace-pre-wrap break-words">{observation}</p> : null}
        {imageIds.length ? (
          <p className="text-[11px] text-slate-500">参考原图标识：{imageIds.join('、')}</p>
        ) : null}
      </div>
    </LazyDisclosure>
  )
}

const AppliedTextDiff = memo(function AppliedTextDiff({
  field,
  item,
  historical,
  duplicateStem,
  onLocateSource,
}: {
  field: string
  item: AiReviewDisplayItem
  historical: boolean
  duplicateStem: DuplicateStemMatch | null
  onLocateSource?: (request: { imageIds: string[]; field?: string }) => AiReviewSourceLocateResult | void
}) {
  const { prevText, nextText, parts, hasChanges, stacked, inlineTokens } = useMemo(() => {
    const previous = readableCorrectionValue(field, item.before)
    const next = readableCorrectionValue(field, item.after)
    if (duplicateStem) {
      return {
        prevText: previous,
        nextText: next,
        parts: null,
        hasChanges: true,
        stacked: false,
        inlineTokens: null,
      }
    }
    const diffParts = correctionDiffParts(previous, next)
    const changed = Boolean(diffParts?.some((part) => part.kind !== 'same'))
    const compact = previous.length > 160 || next.length > 160
    const built = diffParts && changed ? buildInlineDisplayTokens(diffParts, compact) : null
    const useStacked = item.issue_type === 'formula_structure'
      || item.issue_type === 'formula_script'
      || isLargeReplacement(diffParts, previous, next)
      || Boolean(built?.hasComplexMathChange)
    return {
      prevText: previous,
      nextText: next,
      parts: diffParts,
      hasChanges: changed,
      stacked: useStacked,
      inlineTokens: built?.tokens ?? null,
    }
  }, [duplicateStem, field, item.after, item.before, item.issue_type])

  const beforeLabel = historical ? '当时修改前' : '修改前'
  const afterLabel = historical ? '当时修改后' : '修改后'
  const imageIds = item.evidence?.image_ids ?? []

  if (duplicateStem) {
    return (
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <LazyDisclosure
            className="min-w-0"
            summaryClassName="font-medium text-slate-700 hover:text-slate-900"
            summary="查看删除内容"
          >
            <div className="mt-1.5 rounded border border-rose-200 bg-white p-2 text-slate-900">
              <CorrectionContent text={duplicateStem.deleted} className={MATH_CONTENT_CLASS} />
            </div>
          </LazyDisclosure>
          <LocateSourceAction imageIds={imageIds} field={item.field} onLocateSource={onLocateSource} />
        </div>
        <LazyDisclosure
          className="text-xs text-slate-600"
          summaryClassName="font-medium text-slate-700 hover:text-slate-900"
          summary="查看修改前后原文"
        >
          <div className="mt-1.5 space-y-2">
            <div>
              <p className="mb-1 text-[11px] font-medium text-slate-600">{beforeLabel}</p>
              <div className="rounded border border-slate-200 bg-white p-2 text-slate-900">
                <CorrectionContent text={prevText} className={MATH_CONTENT_CLASS} />
              </div>
            </div>
            <div>
              <p className="mb-1 text-[11px] font-medium text-slate-600">{afterLabel}</p>
              <div className="rounded border border-slate-200 bg-white p-2 text-slate-900">
                <CorrectionContent text={nextText} className={MATH_CONTENT_CLASS} />
              </div>
            </div>
          </div>
        </LazyDisclosure>
      </div>
    )
  }

  return (
    <div className="space-y-2">
      {parts && !hasChanges ? (
        <p className="text-xs text-slate-600">无实质文字或数学符号变化（仅已确认等价排版调整）。</p>
      ) : stacked ? (
        <div data-diff-view="stacked" className="space-y-2 text-xs">
          <div>
            <p className="mb-1 text-[11px] font-medium text-slate-600">{beforeLabel}</p>
            <div className="rounded border border-slate-200 bg-white p-2 text-slate-900">
              <CorrectionContent text={prevText} className={MATH_CONTENT_CLASS} />
            </div>
          </div>
          <div>
            <p className="mb-1 text-[11px] font-medium text-slate-600">{afterLabel}</p>
            <div className="rounded border border-slate-200 bg-white p-2 text-slate-900">
              <CorrectionContent text={nextText} className={MATH_CONTENT_CLASS} />
            </div>
          </div>
        </div>
      ) : inlineTokens ? (
        <div
          data-diff-view="inline"
          className={`whitespace-pre-wrap rounded border border-slate-200 bg-white p-2 font-sans text-xs text-slate-900 ${MATH_CONTENT_CLASS}`}
        >
          {inlineTokens.map((token, index) => {
            if (token.kind === 'math-parts') {
              return (
                <span key={index} className="inline-flex flex-wrap items-baseline gap-0.5 align-baseline">
                  {token.parts.map((part, partIndex) => {
                    const mathNode = <InlineMath math={part.value} renderError={() => <code>{part.value}</code>} />
                    if (part.kind === 'removed') {
                      return <del key={partIndex} className="rounded bg-rose-100 px-0.5 text-rose-950 no-underline">{mathNode}</del>
                    }
                    if (part.kind === 'added') {
                      return <Fragment key={partIndex}>
                        {token.parts[partIndex - 1]?.kind === 'removed' && <span aria-label="改为" className="text-slate-500">→</span>}
                        <ins className="rounded bg-emerald-100 px-0.5 text-emerald-950 no-underline">{mathNode}</ins>
                      </Fragment>
                    }
                    return <span key={partIndex}>{mathNode}</span>
                  })}
                </span>
              )
            }
            const content = <CorrectionContent text={token.value} className="inline" />
            if (token.diff === 'removed') {
              return <div key={index} className="inline rounded bg-rose-100 text-rose-950"><del className="no-underline">{content}</del></div>
            }
            if (token.diff === 'added') {
              const previous = inlineTokens[index - 1]
              return <Fragment key={index}>
                {previous?.kind === 'text' && previous.diff === 'removed' && <span aria-label="改为" className="mx-0.5 text-slate-500">→</span>}
                <div className="inline rounded bg-emerald-100 text-emerald-950"><ins className="no-underline">{content}</ins></div>
              </Fragment>
            }
            return <div key={index} className="inline">{content}</div>
          })}
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-3 text-xs">
        {!stacked ? (
          <LazyDisclosure
            className="min-w-0"
            summaryClassName="font-medium text-slate-700 hover:text-slate-900"
            summary="查看修改前后原文"
          >
            <div className="mt-1.5 space-y-2">
              <div>
                <p className="mb-1 text-[11px] font-medium text-slate-600">{beforeLabel}</p>
                <div className="rounded border border-slate-200 bg-white p-2 text-slate-900">
                  <CorrectionContent text={prevText} className={MATH_CONTENT_CLASS} />
                </div>
              </div>
              <div>
                <p className="mb-1 text-[11px] font-medium text-slate-600">{afterLabel}</p>
                <div className="rounded border border-slate-200 bg-white p-2 text-slate-900">
                  <CorrectionContent text={nextText} className={MATH_CONTENT_CLASS} />
                </div>
              </div>
            </div>
          </LazyDisclosure>
        ) : null}
        <LocateSourceAction imageIds={imageIds} field={item.field} onLocateSource={onLocateSource} />
      </div>
    </div>
  )
})

function DisplayItemCard({
  item,
  historical = false,
  candidate,
  onLocateSource,
}: {
  item: AiReviewDisplayItem
  historical?: boolean
  candidate?: ReviewContextDto['candidate'] | null
  onLocateSource?: (request: { imageIds: string[]; field?: string }) => AiReviewSourceLocateResult | void
}) {
  const duplicateStem = useMemo(() => {
    if (item.outcome !== 'applied' || item.field !== 'stem_text') return null
    if (isEmptyValue(item.before) || isEmptyValue(item.after)) return null
    const before = readableCorrectionValue('stem_text', item.before)
    const after = readableCorrectionValue('stem_text', item.after)
    return detectDuplicateStem('stem_text', before, after)
  }, [item.after, item.before, item.field, item.outcome])

  const heading = formatDisplayItemHeading(item, {
    historical,
    confirmedDuplicateStem: duplicateStem !== null,
  })
  const imageIds = item.evidence?.image_ids ?? []
  const isAppliedText = item.outcome === 'applied' && item.field && item.field !== 'figures' && item.action !== 'exclude_figure'
  const isFigureExclude = item.action === 'exclude_figure'
  const isAppliedFigureAssign = item.outcome === 'applied' && item.field === 'figures' && !isFigureExclude

  return (
    <li className="space-y-2 py-2.5 first:pt-1 last:pb-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="font-medium text-slate-900">{heading.title}</p>
        <span className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${TONE_PILL[heading.outcomeTone]}`}>
          {heading.outcomeLabel}
        </span>
      </div>
      <p className="text-xs text-slate-700">{heading.subtitle}</p>

      {isFigureExclude ? (
        <DisplayFigureExclusionView item={item} candidate={candidate} />
      ) : null}

      {isAppliedFigureAssign ? (
        <DisplayFigureAssignmentView item={item} candidate={candidate} />
      ) : null}

      {isAppliedText && item.field ? (
        <AppliedTextDiff
          field={item.field}
          item={item}
          historical={historical}
          duplicateStem={duplicateStem}
          onLocateSource={onLocateSource}
        />
      ) : (
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <LocateSourceAction imageIds={imageIds} field={item.field} onLocateSource={onLocateSource} />
        </div>
      )}

      <CollapsedEvidence evidence={item.evidence} />
    </li>
  )
}

function DiagnosticsContent({
  review,
  display,
}: {
  review: AiReviewDto
  display?: AiReviewDisplay | null
}) {
  const diag = extractTechnicalDiagnostics(review, display)
  const rows: { label: string; value: string }[] = []
  if (diag.failureReasonLabel) rows.push({ label: '失败原因', value: diag.failureReasonLabel })
  if (diag.modelName) rows.push({ label: '审核模型', value: diag.modelName })
  if (diag.reviewedAt) rows.push({ label: '审核时间', value: diag.reviewedAt })
  if (diag.schema) rows.push({ label: '协议版本', value: diag.schema })
  if (diag.resultVersion) rows.push({ label: '结果版本', value: `v${diag.resultVersion}` })
  if (diag.verificationTriggered) {
    rows.push({
      label: '独立二审',
      value: diag.verificationVerified
        ? '已通过'
        : diag.verificationFailureKind || '未通过',
    })
  }
  if (diag.verificationModel) rows.push({ label: '二审模型', value: diag.verificationModel })
  if (diag.verificationReasons.length) {
    rows.push({ label: '触发二审原因', value: diag.verificationReasons.join('、') })
  }

  if (!rows.length) {
    return <p className="mt-1.5 text-xs text-slate-500">无额外技术诊断记录。</p>
  }

  return (
    <dl className="mt-1.5 grid gap-1 text-xs text-slate-600">
      {rows.map((row) => (
        <div key={row.label} className="flex flex-wrap gap-x-2">
          <dt className="font-medium text-slate-700">{row.label}：</dt>
          <dd className="min-w-0 break-all">{row.value}</dd>
        </div>
      ))}
    </dl>
  )
}

function hasDiagnostics(review: AiReviewDto, display?: AiReviewDisplay | null): boolean {
  const diag = extractTechnicalDiagnostics(review, display)
  return Boolean(
    diag.failureReasonLabel
    || diag.modelName
    || diag.reviewedAt
    || diag.schema
    || diag.resultVersion
    || diag.verificationTriggered
    || diag.verificationModel
    || diag.verificationReasons.length,
  )
}

function InvalidDisplayNotice({
  review,
  solutionFiguresPending,
  candidate,
  onLocateSource,
  onRetryAiReview,
  retryingAiReview = false,
  retryAiReviewDisabled = false,
}: {
  review: AiReviewDto
  solutionFiguresPending: boolean
  candidate?: ReviewContextDto['candidate'] | null
  onLocateSource?: (request: { imageIds: string[]; field?: string }) => AiReviewSourceLocateResult | void
  onRetryAiReview?: () => void
  retryingAiReview?: boolean
  retryAiReviewDisabled?: boolean
}) {
  const showRetryAction = Boolean(onRetryAiReview && candidate?.can_retry_ai_review === true)
  return (
    <section aria-label="AI审核" className="mt-4 space-y-2.5 rounded-lg border border-slate-200 bg-white p-3.5 text-sm text-slate-900">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-slate-900">AI 审核结果无法识别</h3>
        <span className={`rounded-full border px-2 py-0.5 text-xs font-medium ${TONE_PILL.rose}`}>未确认通过</span>
      </div>
      <p className="text-xs text-slate-600">当前审核展示数据格式异常，不能判定为通过，请对照原图人工核对。</p>
      {solutionFiguresPending ? (
        <div className="border-l-2 border-amber-500 pl-2.5 text-xs text-slate-700">
          <p className="font-medium text-amber-900">解析配图待核实</p>
          <p className="mt-0.5">当前题含待核实的解析配图，请在原图区确认后再通过。</p>
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-2 pt-0.5">
        <LocateSourceAction imageIds={[]} onLocateSource={onLocateSource} />
        {showRetryAction ? (
          <button
            type="button"
            disabled={retryingAiReview || retryAiReviewDisabled}
            onClick={onRetryAiReview}
            className="rounded border border-indigo-300 bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100 disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          >
            {retryingAiReview ? '重新 AI 审核中…' : '重新 AI 审核本题'}
          </button>
        ) : null}
      </div>
      {hasDiagnostics(review) ? (
        <LazyDisclosure
          className="border-t border-slate-100 pt-2 text-xs"
          summaryClassName="font-medium text-slate-700"
          summary="技术诊断"
        >
          <DiagnosticsContent review={review} />
        </LazyDisclosure>
      ) : null}
    </section>
  )
}

export function AiReviewDisplayView({
  review,
  rawDisplay,
  solutionFiguresPending = false,
  candidate,
  onLocateSource,
  onRetryAiReview,
  retryingAiReview = false,
  retryAiReviewDisabled = false,
}: {
  review: AiReviewDto
  rawDisplay: unknown
  solutionFiguresPending?: boolean
  candidate?: ReviewContextDto['candidate'] | null
  onLocateSource?: (request: { imageIds: string[]; field?: string }) => AiReviewSourceLocateResult | void
  onRetryAiReview?: () => void
  retryingAiReview?: boolean
  retryAiReviewDisabled?: boolean
}) {
  if (!isAiReviewDisplay(rawDisplay)) {
    return (
      <InvalidDisplayNotice
        review={review}
        solutionFiguresPending={solutionFiguresPending}
        candidate={candidate}
        onLocateSource={onLocateSource}
        onRetryAiReview={onRetryAiReview}
        retryingAiReview={retryingAiReview}
        retryAiReviewDisabled={retryAiReviewDisabled}
      />
    )
  }

  return (
    <ValidAiReviewDisplay
      review={review}
      display={rawDisplay}
      solutionFiguresPending={solutionFiguresPending}
      candidate={candidate}
      onLocateSource={onLocateSource}
      onRetryAiReview={onRetryAiReview}
      retryingAiReview={retryingAiReview}
      retryAiReviewDisabled={retryAiReviewDisabled}
    />
  )
}

function ValidAiReviewDisplay({
  review,
  display,
  solutionFiguresPending,
  candidate,
  onLocateSource,
  onRetryAiReview,
  retryingAiReview = false,
  retryAiReviewDisabled = false,
}: {
  review: AiReviewDto
  display: AiReviewDisplay
  solutionFiguresPending: boolean
  candidate?: ReviewContextDto['candidate'] | null
  onLocateSource?: (request: { imageIds: string[]; field?: string }) => AiReviewSourceLocateResult | void
  onRetryAiReview?: () => void
  retryingAiReview?: boolean
  retryAiReviewDisabled?: boolean
}) {
  const isStale = display.status === 'stale'
  const isFailed = display.status === 'failed'
  const showRetryAction = Boolean(!isStale && onRetryAiReview && candidate?.can_retry_ai_review === true)
  const classified = useMemo(() => classifyDisplayItems(display), [display])
  const regenerationFlag = useMemo(() => detectSolutionRegenerationFlag(review, candidate), [candidate, review])
  const failureReasonText = useMemo(
    () => (isFailed ? resolveFailureReasonLabel(display, review) : ''),
    [display, isFailed, review],
  )
  const diagnostics = useMemo(() => extractTechnicalDiagnostics(review, display), [display, review])
  const header = useMemo(() => resolveDisplayHeader(display, {
    review,
    solutionFiguresPending: !isStale && solutionFiguresPending,
    solutionRegenerationRequired: !isStale && Boolean(regenerationFlag),
    classified,
  }), [classified, display, isStale, regenerationFlag, review, solutionFiguresPending])

  const showPendingConfirm = !isStale && classified.pendingConfirm.length > 0
  const showApplied = !isStale && classified.applied.length > 0
  const conflicts = review.result && 'source_conflicts' in review.result && Array.isArray(review.result.source_conflicts)
    ? review.result.source_conflicts : []
  const sourceNotes = conflicts.map(({ field, evidence }, index) => (
    <div key={index} className="space-y-1 text-xs">
      <p>{field === 'bundle.answer_state' ? '答案' : '解析'} · 来源记录与原图不一致</p>
      <CollapsedEvidence evidence={evidence} />
    </div>
  ))
  const showCheckDetails = !isStale && (
    conflicts.length > 0
    || classified.verified.length > 0
    || diagnostics.verificationTriggered
    || display.status === 'passed'
    || display.status === 'corrected'
  )
  const historicalTotal = classified.historicalApplied.length + classified.historicalOther.length
  const showHistory = isStale && (historicalTotal > 0 || conflicts.length > 0)
  const showDiagMetadata = hasDiagnostics(review, display)
  const showTopLevelDiagnostics = (!isStale && showDiagMetadata) || (isStale && !showHistory && showDiagMetadata)

  const historySummaryLabel = classified.historicalApplied.length > 0
    ? `历史修正记录（${classified.historicalApplied.length} 项）`
    : `历史审核记录（${classified.historicalOther.length + conflicts.length} 项）`

  const verificationIssues = Array.isArray(review.post_repair_verification?.issues)
    ? review.post_repair_verification.issues.filter((issue) => typeof issue.message === 'string' && issue.message.trim())
    : []

  return (
    <section aria-label="AI审核" className="mt-4 space-y-3 rounded-lg border border-slate-200 bg-white p-3.5 text-sm text-slate-900">
      <header className="space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-semibold text-slate-900">{header.title}</h3>
          {!isStale && <span className={`rounded-full border px-2 py-0.5 text-xs font-medium ${TONE_PILL[header.tone]}`}>
            {header.badge}
          </span>}
        </div>
        <p className="text-xs text-slate-600">{header.conclusion}</p>
      </header>

      {solutionFiguresPending ? (
        <div aria-label="解析配图待核实" className="space-y-1.5 border-l-2 border-amber-500 pl-2.5 text-xs">
          <p className="font-medium text-amber-900">解析配图待核实</p>
          <p className="text-slate-700">当前题含待核实的解析配图，请在原图区确认后再通过。</p>
          <LocateSourceAction imageIds={[]} field="figures" onLocateSource={onLocateSource} label="前往原图区核实" />
        </div>
      ) : null}

      {!isStale && regenerationFlag ? (
        <div aria-label="解析待重生成" className="space-y-1 border-l-2 border-amber-400 pl-2.5 text-xs">
          <p className="font-medium text-amber-900">解析待重生成</p>
          <p className="text-slate-700">已标记留待后续 AI 重生成；本次未生成或修复解析，不代表解析已验证正确。</p>
          {regenerationFlag.reason ? (
            <LazyDisclosure
              lazy={false}
              className="text-slate-600"
              summaryClassName="font-medium text-slate-700"
              summary="查看重生成依据"
            >
              <p className="mt-1 whitespace-pre-wrap break-words rounded border border-slate-200 bg-slate-50/60 p-2 text-slate-700">
                {regenerationFlag.reason}
              </p>
            </LazyDisclosure>
          ) : null}
        </div>
      ) : null}

      {/* 0. 审核失败紧凑说明区（单层直出失败原因与原图入口，不折成假待确认项） */}
      {isFailed ? (
        <div
          aria-label="审核失败说明"
          className="space-y-2 border-t border-slate-100 pt-2.5 text-xs"
        >
          <p className="font-medium text-slate-800">失败原因：{failureReasonText}</p>
          <div className="flex flex-wrap items-center gap-2">
            <LocateSourceAction imageIds={[]} onLocateSource={onLocateSource} />
            {showRetryAction ? (
              <button
                type="button"
                disabled={retryingAiReview || retryAiReviewDisabled}
                onClick={onRetryAiReview}
                className="rounded border border-indigo-300 bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100 disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
              >
                {retryingAiReview ? '重新 AI 审核中…' : '重新 AI 审核本题'}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {!isFailed && showRetryAction ? (
        <div aria-label="单题重审操作" className="flex flex-wrap items-center gap-2 border-t border-slate-100 pt-2.5 text-xs">
          <button
            type="button"
            disabled={retryingAiReview || retryAiReviewDisabled}
            onClick={onRetryAiReview}
            className="rounded border border-indigo-300 bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100 disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          >
            {retryingAiReview ? '重新 AI 审核中…' : '重新 AI 审核本题'}
          </button>
          <span className="text-slate-500">仅重跑本题未完成的技术故障审核阶段，不影响本卷其他题目。</span>
        </div>
      ) : null}

      {/* 1. 待确认 / 初审未保存建议（仅此分区默认展开） */}
      {showPendingConfirm ? (
        <LazyDisclosure
          defaultOpen
          className="border-t border-slate-100 pt-2.5"
          summaryClassName="font-medium text-slate-900"
          summary={isFailed
            ? `初审未保存建议（${classified.pendingConfirm.length} 项）`
            : `待确认（${classified.pendingConfirm.length} 项）`}
        >
          <ul aria-label={isFailed ? '初审未保存建议' : '待确认事项'} className="mt-2 divide-y divide-slate-100">
            {classified.pendingConfirm.map((item, index) => (
              <DisplayItemCard
                key={`pending-${item.field ?? 'all'}-${item.issue_type ?? item.action}-${index}`}
                item={item}
                candidate={candidate}
                onLocateSource={onLocateSource}
              />
            ))}
          </ul>
        </LazyDisclosure>
      ) : null}

      {/* 2. 已修正（默认折叠） */}
      {showApplied ? (
        <LazyDisclosure
          className="border-t border-slate-100 pt-2.5"
          summaryClassName="font-medium text-slate-900"
          summary={`已修正（${classified.applied.length} 项）`}
        >
          <ul aria-label="已修正事项" className="mt-2 divide-y divide-slate-100">
            {classified.applied.map((item, index) => (
              <DisplayItemCard
                key={`applied-${item.field ?? 'all'}-${item.issue_type ?? item.action}-${index}`}
                item={item}
                candidate={candidate}
                onLocateSource={onLocateSource}
              />
            ))}
          </ul>
        </LazyDisclosure>
      ) : null}

      {/* 3. 核对详情（默认折叠） */}
      {showCheckDetails ? (
        <LazyDisclosure
          className="border-t border-slate-100 pt-2.5"
          summaryClassName="text-xs font-medium text-slate-700"
          summary={classified.verified.length > 0 ? `核对详情（独立二审 ${classified.verified.length} 项）` : '核对详情'}
        >
          <div className="mt-2 space-y-2 text-xs text-slate-700">
            <p className="text-slate-600">
              仅核对题干、选项、答案、解析、备注、公式与配图是否与原图转录一致；不验算、不判断数学正确性、不自动生成答案或解析。
            </p>
            {sourceNotes}
            {diagnostics.verificationTriggered ? (
              <div className="space-y-1 rounded border border-slate-200 bg-slate-50/60 p-2">
                <p className="font-medium text-slate-800">
                  {diagnostics.verificationVerified ? '已通过独立二审复核' : '独立二审未确认通过'}
                  {diagnostics.verificationModel ? ` · ${diagnostics.verificationModel}` : ''}
                </p>
                {diagnostics.verificationReasons.length ? (
                  <p className="text-slate-600">复核触发原因：{diagnostics.verificationReasons.join('、')}</p>
                ) : null}
                {verificationIssues.length ? (
                  <LazyDisclosure
                    className="pt-1"
                    summaryClassName="font-medium text-slate-700"
                    summary="查看独立二审证据意见"
                  >
                    <ul className="mt-1 list-disc space-y-1 pl-4 text-slate-600">
                      {verificationIssues.map((issue, idx) => (
                        <li key={idx} className="whitespace-pre-wrap break-words">{issue.message}</li>
                      ))}
                    </ul>
                  </LazyDisclosure>
                ) : null}
              </div>
            ) : null}
            {classified.verified.length > 0 ? (
              <ul aria-label="独立二审确认事项" className="divide-y divide-slate-100">
                {classified.verified.map((item, index) => (
                  <DisplayItemCard
                    key={`verified-${item.field ?? 'all'}-${item.issue_type ?? item.action}-${index}`}
                    item={item}
                    candidate={candidate}
                    onLocateSource={onLocateSource}
                  />
                ))}
              </ul>
            ) : null}
          </div>
        </LazyDisclosure>
      ) : null}

      {/* 4. 历史记录（过期默认折叠，显示 ▸ 历史修正记录（N 项）） */}
      {showHistory ? (
        <LazyDisclosure
          className="border-t border-slate-100 pt-2.5"
          summaryClassName="text-xs font-medium text-slate-700"
          summary={historySummaryLabel}
        >
          <div className="mt-2 space-y-3">
            {classified.historicalApplied.length > 0 ? (
              <ul aria-label="历史修正记录" className="divide-y divide-slate-100">
                {classified.historicalApplied.map((item, index) => (
                  <DisplayItemCard
                    key={`hist-applied-${item.field ?? 'all'}-${item.issue_type ?? item.action}-${index}`}
                    item={item}
                    historical
                    candidate={candidate}
                    onLocateSource={onLocateSource}
                  />
                ))}
              </ul>
            ) : null}
            {classified.historicalOther.length > 0 ? (
              <div className="space-y-1 border-t border-slate-100 pt-2">
                <p className="text-xs font-medium text-slate-600">其他历史记录</p>
                <ul aria-label="其他历史记录" className="divide-y divide-slate-100">
                  {classified.historicalOther.map((item, index) => (
                    <DisplayItemCard
                      key={`hist-other-${item.field ?? 'all'}-${item.issue_type ?? item.action}-${index}`}
                      item={item}
                      historical
                      candidate={candidate}
                      onLocateSource={onLocateSource}
                    />
                  ))}
                </ul>
              </div>
            ) : null}
            {sourceNotes}
            {showDiagMetadata ? (
              <LazyDisclosure
                className="border-t border-slate-100 pt-2 text-xs"
                summaryClassName="font-medium text-slate-700"
                summary="技术诊断"
              >
                <DiagnosticsContent review={review} display={display} />
              </LazyDisclosure>
            ) : null}
          </div>
        </LazyDisclosure>
      ) : null}

      {/* 5. 技术诊断（默认折叠，绝不展示 item.code） */}
      {showTopLevelDiagnostics ? (
        <LazyDisclosure
          className="border-t border-slate-100 pt-2.5"
          summaryClassName="text-xs font-medium text-slate-600"
          summary="技术诊断"
        >
          <DiagnosticsContent review={review} display={display} />
        </LazyDisclosure>
      ) : null}
    </section>
  )
}
