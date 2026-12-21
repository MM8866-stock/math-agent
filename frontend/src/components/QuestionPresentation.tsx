/** 按已声明的唯一引文排图；不改写原文，不以页码、图序或标题推断图文语义。 */
import { Fragment, type ReactNode } from 'react'
import type { QuestionFigureDto } from '@/lib/api'
import { FigureImage, QuestionContent, QUESTION_MATH_PATTERN, questionFigures, type QuestionFigure } from './QuestionContent'

const sectionNames = {
  stem_condition: '题干条件', solution_step: '解析步骤', stem_note: '题目备注', solution_note: '解析备注', teaching: '教学材料',
}
type Field = 'stem_text' | 'answer_text' | 'analysis_text' | 'solution_text' | 'key_point_text' | 'notes_text'
type Source = Partial<Record<Field, string | null>> & {
  figures?: QuestionFigureDto[] | null
  content_provenance?: { presentation?: unknown } | null
}
type Options = {
  legacySourceMath?: boolean
  resolveUrl: (figure: QuestionFigure) => string
  imageClassName?: string
  renderFigureInfo?: (figure: QuestionFigure) => ReactNode
}
type Insert = { field: Field; at: number; node: () => ReactNode }

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** 切开公式、表格或旧版内嵌图片会破坏富文本。此类位置保留完整原文和原分区。 */
function boundary(text: string | null | undefined, quote: unknown, after: boolean, label: string | null = null): number | null {
  if (!text || typeof quote !== 'string' || !quote.trim()) return null
  const index = text.indexOf(quote)
  if (index < 0 || text.lastIndexOf(quote) !== index) return null
  const end = index + quote.length
  if (/<table\b|!\[[^\]]*\]\(|^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*\|/im.test(text)) return null
  for (const token of text.matchAll(QUESTION_MATH_PATTERN)) {
    if ([index, end].some((edge) => token.index < edge && edge < token.index + token[0].length)) return null
  }
  // 在完整字段上取图号；对截短的 quote 再做正则会把“图10”误认成“图1”。
  let verified = label === null
  for (const number of text.matchAll(/(?:图|圖)\s*[（(]?[零一二三四五六七八九十百0-9０-９A-Za-z甲乙丙丁Ⅰ-Ⅻ①-⑳]+(?:[.-][0-9０-９]+)?[）)]?/gu)) {
    const stop = number.index + number[0].length
    if ([index, end].some((edge) => number.index < edge && edge < stop)) return null
    if (number.index >= index && stop <= end && number[0] === label) verified = true
  }
  if (!verified) return null
  return after ? end : index
}

/** 审核、正式详情、预览及打印共用这一份布局；未定位的图片仍交给原有网格。 */
export function questionPresentation(source: Source, options: Options) {
  const layout = source.content_provenance?.presentation
  const inserts: Insert[] = []
  const placed = new Set<string>()
  const figures = Array.isArray(source.figures) ? source.figures : []
  if (record(layout) && layout.schema === 'pdf-links-v1' && Array.isArray(layout.anchors) && Array.isArray(layout.sections)) {
    const available = questionFigures(figures)
    const anchors = layout.anchors.filter(record)
    for (const anchor of anchors) {
      const { field, mode, label } = anchor
      if ((field !== 'stem_text' && field !== 'answer_text' && field !== 'solution_text')
        || (mode !== 'place' && mode !== 'cite') || !(label === null || (typeof label === 'string' && label.length <= 32))) continue
      const matches = available.filter((f) => f.artifactId === anchor.artifact_id)
      const image = matches[0]
      if (matches.length !== 1 || !image.role || image.optionLabel
        || (field === 'stem_text' && image.role !== 'stem')
        || (mode === 'place' && field !== 'stem_text' && image.role !== 'solution')) continue
      const at = boundary(source[field], anchor.quote, true, label)
      if (at === null) continue
      const caption = label?.trim() || (image.role === 'stem' ? '题干配图' : '解析配图')
      if (mode === 'cite') {
        inserts.push({ field, at, node: () => <span data-paper-print-hide className="ml-1 rounded bg-slate-100 px-1 text-xs text-slate-600">引用：{caption}</span> })
        continue
      }
      if (anchors.filter((a) => a.mode === 'place' && a.artifact_id === image.artifactId).length !== 1) continue
      placed.add(image.artifactId)
      inserts.push({ field, at, node: () => (
        <figure className="my-3 min-w-0 rounded-lg border border-slate-200 bg-white p-3">
          <FigureImage src={options.resolveUrl(image)} alt={caption} className={options.imageClassName ?? 'max-h-96 w-full object-contain'} />
          <figcaption className="mt-2 break-words text-xs text-slate-600">{caption}</figcaption>
          {options.renderFigureInfo?.(image)}
        </figure>
      ) })
    }
    for (const section of layout.sections.filter(record)) {
      const kind = section.kind
      if (typeof kind !== 'string' || !Object.hasOwn(sectionNames, kind)) continue
      const field = kind === 'stem_condition' ? 'stem_text' : kind === 'solution_step' ? 'solution_text' : 'notes_text'
      if (section.field !== field) continue
      const at = boundary(source[field], section.quote, false)
      if (at === null) continue
      inserts.push({ field, at, node: () => <span data-paper-print-hide className="mr-1 rounded bg-indigo-50 px-1 text-xs text-indigo-800">
        {sectionNames[kind as keyof typeof sectionNames]}
      </span> })
    }
  }

  function orderedInserts(field: Field) {
    return inserts.filter((entry) => entry.field === field).sort((a, b) => a.at - b.at)
  }

  /** 判断某字段的全部已声明图文锚点/分区标记是否都安全落在指定区间内且不切开禁区（如完形空位）。 */
  function canRenderRange(field: Field, start: number, end: number, forbiddenRanges?: Array<[number, number]>): boolean {
    for (const entry of inserts) {
      if (entry.field !== field) continue
      if (entry.at < start || entry.at > end) return false
      if (forbiddenRanges?.some(([fStart, fEnd]) => fStart < entry.at && entry.at < fEnd)) return false
    }
    return true
  }

  /** 仅当 canRenderRange 为 true 时使用，按相对偏移在字段子区间内保真渲染锚定配图与标记。 */
  function renderRange(
    field: Field,
    start: number,
    end: number,
    className = '',
    renderText?: (slice: string, inline: boolean) => ReactNode,
  ): ReactNode {
    const slice = (source[field] || '').slice(start, end)
    const mathProps = options.legacySourceMath && field === 'stem_text' ? { legacySourceArcs: true, legacySourceSqrtFraction: true } : {}
    const ordered = orderedInserts(field)
    if (!ordered.length) {
      return renderText ? renderText(slice, false) : <QuestionContent {...mathProps} text={slice} className={className} />
    }
    const tail = slice.slice(ordered[ordered.length - 1].at - start)
    return <div className={`min-w-0 whitespace-pre-wrap ${className}`}>
      {ordered.map(({ at, node }, index) => {
        const previous = index > 0 ? ordered[index - 1].at - start : 0
        const before = slice.slice(previous, at - start)
        return <Fragment key={index}>
          {before ? (renderText ? renderText(before, true) : <QuestionContent {...mathProps} text={before} className="inline" />) : null}
          {node()}
        </Fragment>
      })}
      {tail ? (renderText ? renderText(tail, true) : <QuestionContent {...mathProps} text={tail} className="inline" />) : null}
    </div>
  }

  function render(field: Field, fallback = '', className = '') {
    const text = source[field]
    if (text) return renderRange(field, 0, text.length, className)
    return <QuestionContent text={fallback} className={className} />
  }
  return { render, canRenderRange, renderRange, remaining: figures.filter((f) => !placed.has(f?.artifact_id)) }
}
