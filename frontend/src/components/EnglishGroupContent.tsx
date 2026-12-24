/**
 * 模块职责：上海英语阅读理解与完形填空的可复用分区阅读与列表紧凑预览组件。
 */

'use client'

import { Fragment, type ReactNode } from 'react'

import { QuestionContent, QuestionContentWithFigures, inlineFigurePaths, type QuestionFigure } from '@/components/QuestionContent'
import type { EnglishGroupDto, EnglishGroupItemDto, EnglishGroupKind, EnglishReadingPassage } from '@/lib/api/types'
import {
  CLOZE_BLANK_PATTERN,
  clozeBlankRanges,
  englishGroupRangeLabel,
  type ValidatedEnglishGroup,
} from '@/lib/english-group'
import { normalizeEnglishReadingPassage } from '@/lib/subjects'
import { questionPreview } from '@/lib/view-models/question-preview'

const HTML_TABLE_SPLIT_PATTERN = /(<table\b[^>]*>[\s\S]*?<\/table\s*>)/gi
const HTML_TABLE_TEST_PATTERN = /^<table\b/i
const CLOZE_LONG_OPTION_CHARS = 22

export function canUseEnglishGroupLayout(
  resolved: ValidatedEnglishGroup | null,
  stemText: string | null | undefined,
  canRenderRange: (field: 'stem_text', start: number, end: number, forbiddenRanges?: Array<[number, number]>) => boolean,
): resolved is ValidatedEnglishGroup {
  if (!resolved || typeof stemText !== 'string') return false
  const forbidden = resolved.kind === 'cloze'
    ? clozeBlankRanges(stemText, resolved.passageStart, resolved.passageEnd)
    : undefined
  return canRenderRange('stem_text', resolved.passageStart, resolved.passageEnd, forbidden)
}

function renderClozeSegment(
  segment: string,
  compact: boolean,
): ReactNode[] {
  const blankClassName = compact
    ? 'mx-0.5 inline-flex min-w-[2.25rem] items-baseline justify-center border-b border-slate-600 px-1 text-center text-xs font-semibold leading-tight tabular-nums text-slate-800'
    : 'mx-1 inline-flex min-w-[3.25rem] items-baseline justify-center rounded-t-sm border-b-2 border-slate-700 bg-slate-100/80 px-2 text-center text-[0.9em] font-semibold leading-tight tabular-nums text-slate-900 print:border-black print:bg-transparent print:text-black'
  const nodes: ReactNode[] = []
  let cursor = 0

  for (const match of segment.matchAll(CLOZE_BLANK_PATTERN)) {
    const start = match.index
    const number = match[1]
    if (start > cursor) {
      nodes.push(
        <QuestionContent
          key={`t-${cursor}`}
          text={segment.slice(cursor, start)}
          className="inline"
        />,
      )
    }
    nodes.push(
      <span
        key={`b-${start}`}
        data-cloze-blank={number}
        aria-label={`第 ${number} 空`}
        className={blankClassName}
      >
        {number}
      </span>,
    )
    cursor = start + match[0].length
  }

  if (cursor < segment.length) {
    nodes.push(
      <QuestionContent
        key={`t-${cursor}`}
        text={segment.slice(cursor)}
        className="inline"
      />,
    )
  }

  return nodes
}

function ClozePassageText({
  text,
  className = '',
  inline = false,
  compact = false,
}: {
  text: string
  className?: string
  inline?: boolean
  compact?: boolean
}) {
  const parts = /<table\b/i.test(text) ? text.split(HTML_TABLE_SPLIT_PATTERN) : [text]
  const content = parts.map((part, index) => {
    if (!part) return null
    if (HTML_TABLE_TEST_PATTERN.test(part)) {
      return (
        <QuestionContent
          key={`tbl-${index}`}
          text={part}
        />
      )
    }
    return (
      <Fragment key={`seg-${index}`}>
        {renderClozeSegment(part, compact)}
      </Fragment>
    )
  })

  if (inline) return <>{content}</>
  return <div className={`min-w-0 whitespace-pre-wrap ${className}`}>{content}</div>
}

function hasLongClozeOption(item: EnglishGroupItemDto): boolean {
  return item.options.some((option) => {
    const trimmed = option.text.trim()
    return trimmed.length > CLOZE_LONG_OPTION_CHARS || trimmed.includes('\n')
  })
}

/** 统一突出展示阅读理解「A篇 / B篇 / C篇」标签；打印时保持清晰可见。 */
export function EnglishReadingPassageBadge({
  passage,
  compact = false,
}: {
  passage: EnglishReadingPassage
  compact?: boolean
}) {
  return (
    <span
      data-english-reading-passage={passage}
      className={
        compact
          ? 'inline-flex shrink-0 items-center rounded border border-teal-200/90 bg-teal-50 px-1.5 py-0.5 text-xs font-semibold leading-4 text-teal-800 print:border-black print:bg-transparent print:text-black'
          : 'inline-flex shrink-0 items-center rounded-md border border-teal-200/90 bg-teal-50 px-2 py-0.5 text-xs font-semibold text-teal-800 print:border-black print:bg-transparent print:text-black'
      }
    >
      {passage}篇
    </span>
  )
}

export interface EnglishGroupViewProps {
  resolved: ValidatedEnglishGroup
  /** 仅阅读理解且后端显式提供时展示「A篇/B篇/C篇」；缺省不猜测。 */
  readingPassage?: EnglishReadingPassage | null
  /** 若存在已核验的 pdf-links-v1 布局，可传入范围渲染器以保真插入 passage 内的定位配图与标记。 */
  renderPassage?: (className: string, renderText?: (slice: string, inline: boolean) => ReactNode) => ReactNode
  /** 未被内联定位的题干配图，随原文区块一并展示，不丢图、不重复。 */
  passageFigures?: ReactNode
  /** 审核只读预览等窄栏使用 compact；详情与组卷使用 default。 */
  density?: 'default' | 'compact'
  /** 覆盖原文文本字号与行高。 */
  passageClassName?: string
  /** 题干内联受控配图（如题组小题的纯图片选项）按原位显示；调用方须把这些图从 passageFigures 中去掉。 */
  inlineFigures?: { figures: QuestionFigure[]; resolveUrl: (figure: QuestionFigure) => string }
}

/** 完整分区视图：阅读理解分为「阅读原文」+「小题」；完形填空分为「完形原文」+「分空选项」。 */
export function EnglishGroupView({
  resolved,
  readingPassage,
  renderPassage,
  passageFigures,
  density = 'default',
  passageClassName,
  inlineFigures,
}: EnglishGroupViewProps) {
  const { kind, group } = resolved
  const compact = density === 'compact'
  const isReading = kind === 'reading_comprehension'
  const passageTitle = isReading ? '阅读原文' : '完形原文'
  const itemsTitle = isReading ? '小题' : '分空选项'
  const passageBadge = normalizeEnglishReadingPassage(kind, readingPassage)
  const rangeLabel = englishGroupRangeLabel(kind, group.items)

  const resolvedPassageClass = passageClassName ?? (
    compact
      ? 'text-sm leading-7 text-slate-800 [overflow-wrap:anywhere]'
      : 'text-base leading-[1.9] text-[#192d3d] [overflow-wrap:anywhere]'
  )
  const passageBoxClass = compact
    ? 'min-w-0 rounded-lg border border-slate-200/90 bg-white px-3.5 py-3'
    : 'min-w-0 rounded-xl border border-slate-200/90 bg-slate-50/55 px-4 py-4 sm:px-5 sm:py-5 print:rounded-none print:border-0 print:bg-transparent print:p-0'

  const renderText = (text: string, className: string, imageAlt?: string) => inlineFigures
    ? <QuestionContentWithFigures text={text} className={className} imageAlt={imageAlt} {...inlineFigures} />
    : <QuestionContent text={text} className={className} />

  // 纯图片选项按基线对齐会把标签压到图片底部，含内联图时改为顶部对齐。
  const figureAlign = (text: string) => inlineFigures && inlineFigurePaths(text).size ? 'items-start' : 'items-baseline'

  const renderClozeSlice = (slice: string, inline: boolean) => (
    <ClozePassageText
      text={slice}
      inline={inline}
      className={inline ? '' : resolvedPassageClass}
    />
  )

  const passageNode = isReading
    ? (renderPassage
      ? renderPassage(resolvedPassageClass, inlineFigures
        ? (slice, inline) => renderText(slice, inline ? 'inline' : resolvedPassageClass)
        : undefined)
      : renderText(group.passage, resolvedPassageClass))
    : (renderPassage
      ? renderPassage(resolvedPassageClass, renderClozeSlice)
      : renderClozeSlice(group.passage, false))

  return (
    <div className={compact ? 'min-w-0 space-y-4' : 'min-w-0 space-y-5'} data-english-group={kind}>
      <section aria-label={passageTitle} className={passageBoxClass}>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-200/80 pb-2 print:mb-2 print:border-slate-300 print:pb-1">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="text-xs font-semibold tracking-wide text-slate-600 print:text-black">{passageTitle}</h4>
            {passageBadge ? <EnglishReadingPassageBadge passage={passageBadge} compact={compact} /> : null}
          </div>
          <span data-paper-print-hide className="text-xs tabular-nums text-slate-500">{rangeLabel}</span>
        </div>
        {passageNode}
        {passageFigures}
      </section>

      <section aria-label={itemsTitle} className="min-w-0 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200/70 pb-1.5 print:border-slate-300 print:pb-1">
          <h4 className="text-xs font-semibold tracking-wide text-slate-600 print:text-black">{itemsTitle}</h4>
          <span data-paper-print-hide className="text-xs tabular-nums text-slate-500">{rangeLabel}</span>
        </div>

        {isReading ? (
          <ol aria-label="阅读理解小题" className={compact ? 'min-w-0 space-y-2.5' : 'min-w-0 space-y-3.5 print:space-y-2.5'}>
            {group.items.map((item) => (
              <li
                key={item.number}
                className={
                  compact
                    ? 'min-w-0 rounded-lg border border-slate-200/90 bg-white px-3.5 py-3'
                    : 'min-w-0 rounded-xl border border-slate-200/90 bg-white px-4 py-3.5 sm:px-5 sm:py-4 print:rounded-none print:border-0 print:bg-transparent print:px-0 print:py-1.5'
                }
              >
                <div className={`flex min-w-0 items-baseline gap-2 font-medium text-slate-900 [overflow-wrap:anywhere] ${compact ? 'text-sm leading-6' : 'text-[15px] leading-7 sm:text-base'}`}>
                  <span className="shrink-0 font-semibold tabular-nums text-slate-900">{item.number}.</span>
                  {renderText(item.stem, 'min-w-0 flex-1')}
                </div>
                <ol
                  aria-label={`第 ${item.number} 题选项`}
                  className={compact ? 'mt-2 space-y-1 pl-1 text-sm leading-6' : 'mt-2.5 space-y-1.5 pl-1 text-[15px] leading-7 sm:pl-6 print:mt-1.5 print:space-y-1'}
                >
                  {item.options.map((option) => (
                    <li
                      key={option.label}
                      className={`grid min-w-0 grid-cols-[1.6rem_minmax(0,1fr)] ${figureAlign(option.text)} gap-1.5 rounded-md px-1.5 py-0.5 text-slate-800 print:px-0`}
                    >
                      <span className="font-semibold text-slate-700">{option.label}.</span>
                      {renderText(option.text, 'min-w-0 [overflow-wrap:anywhere]', `第 ${item.number} 题选项 ${option.label} 配图`)}
                    </li>
                  ))}
                </ol>
              </li>
            ))}
          </ol>
        ) : (
          <ol
            aria-label="完形分空选项"
            className={
              compact
                ? 'min-w-0 divide-y divide-slate-200/80 rounded-lg border border-slate-200/90 bg-white'
                : 'min-w-0 divide-y divide-slate-200/80 rounded-xl border border-slate-200/90 bg-white print:divide-slate-300 print:rounded-none print:border-0'
            }
          >
            {group.items.map((item) => {
              const longRow = hasLongClozeOption(item)
              const optionGridClass = longRow
                ? 'grid min-w-0 grid-cols-1 gap-x-4 gap-y-1.5 sm:grid-cols-2 print:grid-cols-2'
                : compact
                  ? 'grid min-w-0 grid-cols-1 gap-x-3 gap-y-1 sm:grid-cols-2 2xl:grid-cols-4'
                  : 'grid min-w-0 grid-cols-1 gap-x-4 gap-y-1.5 sm:grid-cols-2 md:grid-cols-4 print:grid-cols-4'

              return (
                <li
                  key={item.number}
                  className={
                    compact
                      ? 'grid min-w-0 grid-cols-[2.25rem_minmax(0,1fr)] items-baseline gap-x-2 px-3 py-2 text-sm leading-6'
                      : 'grid min-w-0 grid-cols-[2.5rem_minmax(0,1fr)] items-baseline gap-x-2.5 px-3.5 py-2.5 text-[15px] leading-7 sm:px-4 print:px-0 print:py-1.5'
                  }
                >
                  <span className="shrink-0 text-right font-semibold tabular-nums text-slate-700 print:text-black">
                    {item.number}.
                  </span>
                  <ol aria-label={`第 ${item.number} 空选项`} className={optionGridClass}>
                    {item.options.map((option) => (
                      <li
                        key={option.label}
                        className={`grid min-w-0 grid-cols-[1.4rem_minmax(0,1fr)] ${figureAlign(option.text)} gap-1 text-slate-800`}
                      >
                        <span className="font-semibold text-slate-600 print:text-black">{option.label}.</span>
                        {renderText(option.text, 'min-w-0 [overflow-wrap:anywhere]', `第 ${item.number} 空选项 ${option.label} 配图`)}
                      </li>
                    ))}
                  </ol>
                </li>
              )
            })}
          </ol>
        )}
      </section>
    </div>
  )
}

export interface EnglishGroupPreviewProps {
  kind: EnglishGroupKind
  group: EnglishGroupDto
  className?: string
}

/** 列表卡片用紧凑预览：仅展示原文节选与题号范围/数量，不在列表中铺满长文与逐题选项。 */
export function EnglishGroupPreview({
  kind,
  group,
  className = '',
}: EnglishGroupPreviewProps) {
  const isReading = kind === 'reading_comprehension'
  const excerpt = questionPreview(group.passage).replace(/\s+/g, ' ').slice(0, 400)
  const rangeLabel = englishGroupRangeLabel(kind, group.items)

  return (
    <div className={`min-w-0 space-y-1.5 ${className}`} data-english-group-preview={kind}>
      <div className="flex flex-wrap items-center gap-1.5 text-xs font-normal">
        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-medium text-slate-700">
          {isReading ? '阅读原文' : '完形原文'}
        </span>
        <span className="rounded bg-indigo-50/80 px-1.5 py-0.5 font-medium tabular-nums text-indigo-700">
          {rangeLabel}
        </span>
      </div>
      <div className="line-clamp-3 min-w-0 overflow-hidden text-sm font-normal leading-6 text-slate-800 [overflow-wrap:anywhere]">
        {isReading ? (
          <QuestionContent
            text={excerpt}
            className="min-w-0 break-words"
          />
        ) : (
          <ClozePassageText
            text={excerpt}
            compact
          />
        )}
      </div>
    </div>
  )
}
