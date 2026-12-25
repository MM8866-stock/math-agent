// 模块职责：前端可复用界面组件（frontend/src/components/QuestionContent.tsx）。
/**
 * 模块职责：题干富文本渲染，负责公式、数据表格、选项与题图的统一展示。
 */

'use client'

import { Fragment, memo, type ReactNode, useMemo, useState, useSyncExternalStore } from 'react'
import { BlockMath, InlineMath } from 'react-katex'

import { mayContainQuestionTable, parseQuestionTables } from '@/lib/question-tables'
import { isOptionLabel, optionArray } from '@/lib/question-options'
import { useAuth } from '@/lib/auth/AuthProvider'
import { QuestionMath } from './QuestionMath'

// 用 useSyncExternalStore 区分服务端与客户端首帧：服务端先输出纯文本，避免水合不一致。
const subscribeToClient = () => () => {}
const clientSnapshot = () => true
const serverSnapshot = () => false


/** 短数据单元格保持单行便于对齐；成段文字或含换行的单元格换行左对齐，避免整表横向滚动才能读完。 */
const LONG_CELL_CHARS = 40

function tableCellLayout(text: string, cellIndex: number): string {
  if (text.length > LONG_CELL_CHARS || text.includes('\n')) return 'whitespace-pre-wrap min-w-56 max-w-md text-left'
  return `whitespace-nowrap ${cellIndex === 0 ? 'text-left' : 'text-center'}`
}

/** 渲染题干内容：客户端就绪后解析数据表格，并把公式交给 KaTeX 渲染。 */
export const QuestionContent = memo(function QuestionContent({
  text,
  className = '',
  legacySourceArcs = false,
  legacySourceSqrtFraction = false,
}: {
  text: string
  className?: string
  legacySourceArcs?: boolean
  legacySourceSqrtFraction?: boolean
}) {
  const clientReady = useSyncExternalStore(subscribeToClient, clientSnapshot, serverSnapshot)
  const nodes = useMemo(() => {
    const blocks = clientReady && mayContainQuestionTable(text) ? parseQuestionTables(text) : null
    if (!blocks) return renderMath(text, legacySourceArcs, legacySourceSqrtFraction)
    return blocks.map((block, index) => block.kind === 'text' ? (
      <Fragment key={index}>{renderMath(block.text, legacySourceArcs, legacySourceSqrtFraction)}</Fragment>
    ) : (
      <div key={index} role="region" aria-label="题目数据表格" tabIndex={0} className="my-4 max-w-full overflow-x-auto rounded-md border border-slate-200">
        <table className="w-max min-w-full border-collapse text-sm">
          {block.caption ? <caption className="p-2 text-left">{renderMath(block.caption, legacySourceArcs, legacySourceSqrtFraction)}</caption> : null}
          <tbody>
            {block.rows.map((row, rowIndex) => (
              <tr key={rowIndex}>
                {row.map((cell, cellIndex) => {
                  const Cell = cell.header ? 'th' : 'td'
                  return (
                    <Cell key={cellIndex} colSpan={cell.colSpan} rowSpan={cell.rowSpan} className={`border border-slate-200 px-3 py-2 align-middle ${tableCellLayout(cell.text, cellIndex)} ${cell.header ? 'bg-slate-50 font-semibold' : 'font-normal'}`}>
                      {renderMath(cell.text, legacySourceArcs, legacySourceSqrtFraction)}
                    </Cell>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    ))
  }, [text, clientReady, legacySourceArcs, legacySourceSqrtFraction])
  return <div className={`min-w-0 whitespace-pre-wrap ${className}`}>{nodes}</div>
})

/**
 * 渲染题目选项列表；解析不出选项时返回 null。
 *
 * 结构化纯图选项（text 为空）按标签展示其关联配图；关联配图只在选项区显示，
 * 不在题干配图网格重复列出。旧字符串数组与缺 label 的对象按位置补标签。
 */
export function QuestionOptions({
  value,
  figures,
  resolveUrl,
  imageClassName = 'max-h-96 w-full object-contain',
}: {
  value: unknown
  /** 题目配图引用：用于按 option_label 把配图挂到对应选项下。 */
  figures?: unknown
  /** 受控配图 URL 解析；缺省时保留占位说明，不把占位当成功。 */
  resolveUrl?: (figure: QuestionFigure) => string
  /** 选项配图比题库详情页可以更小；默认沿用详情页高度。 */
  imageClassName?: string
}) {
  const entries = optionEntries(value)
  if (!entries.length) return null
  const optionFigures = questionFigures(figures).filter((figure) => figure.optionLabel !== null)

  return (
    <ol aria-label="题目选项" className="mt-4 space-y-2 rounded-lg bg-slate-50 p-4 text-sm text-slate-800">
      {entries.map(([label, content], index) => {
        const bound = optionFigures.filter((figure) => figure.optionLabel === label)
        return (
          <li key={`${label}-${index}`} className="grid grid-cols-[2rem_1fr] gap-2">
            <span className="font-medium">{label}</span>
            <div className="min-w-0 space-y-2">
              {content.trim() ? <QuestionContent text={content} /> : !bound.length ? <span className="text-amber-800">选项内容缺失</span> : null}
              {bound.length ? (
                <div className="grid gap-3 sm:grid-cols-2">
                  {bound.map((figure) => (
                    <figure key={`${figure.artifactId}-${figure.path}`} className="overflow-hidden rounded-lg border border-slate-200 bg-white p-3">
                      {resolveUrl ? (
                        <FigureImage src={resolveUrl(figure)} alt={`选项 ${label} 配图`} className={imageClassName} />
                      ) : (
                        <div className="flex min-h-28 items-center justify-center text-sm text-slate-500">请在来源 PDF 中查看题图</div>
                      )}
                      <figcaption className="mt-2 break-all text-xs text-slate-500">{`选项 ${label} 配图`}</figcaption>
                    </figure>
                  ))}
                </div>
              ) : null}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

export function FigureImage({ src, alt, className }: { src: string; alt: string; className: string }) {
  const { checkResourceSession } = useAuth()
  const [failedSrc, setFailedSrc] = useState<string | null>(null)
  if (!src || failedSrc === src) return <div className="flex flex-wrap items-center gap-2 text-sm text-amber-800">
    <p role="alert">图片不可用。</p>
    {src ? <button type="button" data-paper-print-hide aria-label={`重试加载${alt}`} onClick={() => setFailedSrc(null)}
      className="rounded border border-amber-300 bg-white px-2 py-1 font-medium">重试加载</button> : null}
  </div>
  // eslint-disable-next-line @next/next/no-img-element -- 同源受保护制品或已取得的 blob URL。
  return <img src={src} alt={alt} loading="lazy" className={className} onError={() => {
    setFailedSrc(src)
    if (src.startsWith('/api/v1/')) checkResourceSession()
  }} />
}

/** 受控配图路径本身就是接口 URL，标题位置显示它等于给审核员看一串乱码；非 URL 路径（旧流程）原样保留。 */
const CONTROLLED_FIGURE_URL_RE =
  /^\/api\/v1\/(?:question-candidates\/[^/]{1,80}\/figures\/[^/]{1,80}|imports\/[^/]{1,80}\/question-source-bundles\/[^/]{1,80}\/figures\/[^/]{1,80})$/

/** 生成配图标题：受控接口 URL 显示为「题图 N」，其他路径原样保留。 */
export function figureCaption(path: string, index: number): string {
  return CONTROLLED_FIGURE_URL_RE.test(path) ? `题图 ${index + 1}` : path
}

/** 已经是序号标题的图注，例如 figureCaption 的输出，也是调用方直接传进来的图注。 */
const INDEXED_CAPTION_RE = /^题图 \d+$/

/**
 * 图片的可访问名：真实路径沿用旧行为带 `题图` 前缀，序号标题不重复加前缀。
 *
 * 参数:
 * caption: 图注（可见文本）。
 * path: 原始路径，与 caption 相同表示这条路径本身就是图注。
 *
 * 返回:
 * 用作 img alt 的字符串。
 */
export function figureImageLabel(caption: string, path: string): string {
  return caption === path && !INDEXED_CAPTION_RE.test(caption) ? `题图 ${caption}` : caption
}

const INLINE_FIGURE_SPLIT_RE = /(!\[[^\]]*\]\((?:<[^>]+>|[^)\s]+)\))/g
const INLINE_FIGURE_PART_RE = /^!\[[^\]]*\]\((?:<([^>]+)>|([^)\s]+))\)$/

/** 正文中内联引用的受控配图路径；非受控目标（外链、旧文件名）不算，不会被当成图片请求。 */
export function inlineFigurePaths(text: string | null | undefined): Set<string> {
  const paths = new Set<string>()
  for (const piece of (text ?? '').split(INLINE_FIGURE_SPLIT_RE)) {
    const match = INLINE_FIGURE_PART_RE.exec(piece)
    const path = match ? match[1] || match[2] : null
    if (path && CONTROLLED_FIGURE_URL_RE.test(path)) paths.add(path)
  }
  return paths
}

/**
 * 按原位渲染正文内联配图：只按精确受控路径匹配本题题干图，找不到时如实提示，不猜配图归属。
 * 没有受控内联引用时与 QuestionContent 完全一致。
 */
export function QuestionContentWithFigures({
  text,
  figures,
  resolveUrl,
  className = '',
  imageAlt = '题干配图',
  imageClassName = 'max-h-64 max-w-full object-contain',
}: {
  text: string
  figures: QuestionFigure[]
  resolveUrl: (figure: QuestionFigure) => string
  className?: string
  imageAlt?: string
  imageClassName?: string
}) {
  if (!inlineFigurePaths(text).size) return <QuestionContent text={text} className={className} />
  return <div className={`min-w-0 whitespace-pre-wrap ${className}`}>
    {text.split(INLINE_FIGURE_SPLIT_RE).map((piece, index) => {
      const match = INLINE_FIGURE_PART_RE.exec(piece)
      const path = match ? match[1] || match[2] : null
      if (!path || !CONTROLLED_FIGURE_URL_RE.test(path)) {
        return piece ? <QuestionContent key={index} text={piece} className="inline" /> : null
      }
      const figure = figures.find((item) => item.path === path && item.role === 'stem')
      if (!figure) {
        return <span key={index} role="alert" className="my-2 block rounded border border-amber-200 p-2 text-amber-900">原文图片引用尚未匹配题干资产，请对照原图核对；不会猜测配图归属。</span>
      }
      return <span key={index} className="my-2 block"><FigureImage src={resolveUrl(figure)} alt={imageAlt} className={imageClassName} /></span>
    })}
  </div>
}

/** 题图引用：制品 ID、访问路径与归属（题干/解答/未分类）。 */
export interface QuestionFigure {
  artifactId: string
  path: string
  role: 'stem' | 'solution' | null
  /** 选项身份 A—H：题干图可关联到实际存在的选项标签；非法值按未关联处理。 */
  optionLabel: string | null
}

/** 渲染题图网格；没有符合 role 的图时返回 null，缺少 resolveUrl 时只显示占位文案。 */
export function QuestionFigures({
  value,
  resolveUrl,
  role,
  label = '题图',
  imageLabel,
  renderFigureInfo,
  imageClassName = 'max-h-96 w-full object-contain',
}: {
  value: unknown
  resolveUrl?: (figure: QuestionFigure) => string
  role?: 'stem' | 'solution' | 'unclassified'
  label?: string
  imageLabel?: string
  renderFigureInfo?: (figure: QuestionFigure) => ReactNode
  /** 审核预览这类窄栏可以传入更小的显示高度；默认沿用题库详情页的高度。 */
  imageClassName?: string
}) {
  const figures = questionFigures(value)
    .filter((figure) => (role === undefined || (role === 'unclassified' ? figure.role === null : figure.role === role))
      && !(figure.optionLabel !== null && (role === 'stem' || role === undefined)))
    .map((figure, position) => ({ figure, position }))
  if (!figures.length) return null

  return (
    <section aria-label={label} className="mt-4 grid gap-3 sm:grid-cols-2">
      {figures.map(({ figure, position }) => {
        const caption = figureCaption(figure.path, position)
        return (
          <figure key={`${figure.artifactId}-${position}`} className="overflow-hidden rounded-lg border border-slate-200 bg-slate-50 p-3">
            {resolveUrl ? (
              <FigureImage
                src={resolveUrl(figure)}
                alt={imageLabel ? `${imageLabel} ${position + 1}` : figureImageLabel(caption, figure.path)}
                className={imageClassName}
              />
            ) : (
              <div className="flex min-h-28 items-center justify-center text-sm text-slate-500">请在来源 PDF 中查看题图</div>
            )}
            <figcaption title={CONTROLLED_FIGURE_URL_RE.test(figure.path) ? caption : figure.path} className="mt-2 break-all text-xs text-slate-500">{caption}</figcaption>
            {renderFigureInfo?.(figure)}
          </figure>
        )
      })}
    </section>
  )
}

/** 从任意 DTO 字段中提取合法题图列表，非法项直接丢弃。 */
export function questionFigures(value: unknown): QuestionFigure[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((item) => {
    if (!item || typeof item !== 'object') return []
    const record = item as Record<string, unknown>
    if (typeof record.artifact_id !== 'string' || typeof record.path !== 'string' || record.duplicate_of || record.excluded === true) return []
    return [{
      artifactId: record.artifact_id,
      path: record.path,
      role: record.role === 'stem' || record.role === 'solution' ? record.role : null,
      optionLabel: isOptionLabel(record.option_label) ? record.option_label : null,
    }]
  })
}

// 把连续两个及以上的下划线转成 LaTeX 转义写法，避免填空线被当成下标。
function escapeFillInUnderscores(source: string): string {
  let result = ''
  let index = 0

  while (index < source.length) {
    if (source[index] !== '_') {
      result += source[index]
      index += 1
      continue
    }

    let end = index + 1
    while (end < source.length && source[end] === '_') end += 1

    let precedingBackslashes = 0
    for (let cursor = index - 1; cursor >= 0 && source[cursor] === '\\'; cursor -= 1) {
      precedingBackslashes += 1
    }
    const escapedFirstUnderscore = precedingBackslashes % 2 === 1
    const unescapedStart = index + (escapedFirstUnderscore ? 1 : 0)
    if (end - unescapedStart >= 2) {
      result += source.slice(index, unescapedStart)
      for (let cursor = unescapedStart; cursor < end; cursor += 1) result += '\\_'
    } else {
      result += source.slice(index, end)
    }
    index = end
  }

  return result
}

// 按 $…$ / $$…$$ / \[…\] / \(…\) 切分文本，公式段交给 KaTeX，其余按纯文本还原。
export const QUESTION_MATH_PATTERN = /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+?\$)/g

function renderMath(text: string, legacySourceArcs: boolean, legacySourceSqrtFraction: boolean): ReactNode[] {
  const nodes: ReactNode[] = []
  let cursor = 0

  for (const match of text.matchAll(QUESTION_MATH_PATTERN)) {
    const index = match.index
    const token = match[0]
    const block = token.startsWith('$$') || token.startsWith('\\[')
    const delimiterLength = token.startsWith('$') && !token.startsWith('$$') ? 1 : 2
    const originalSource = escapeFillInUnderscores(token.slice(delimiterLength, -delimiterLength))
    // 试卷题干的历史几何弧记号只在传给 KaTeX 时转换，原始 OCR 文本不变。
    const arcSource = legacySourceArcs ? originalSource.replace(/(?<!\\)\\wideparen\{([A-Za-z]{2,3})\}/g, (_match, points: string) => '\\overset{\\frown}{' + points + '}') : originalSource
    // 旧试卷的这个无歧义常量仅在显示时补齐分子分组，不改原字符串。
    const source = legacySourceSqrtFraction && arcSource === String.raw`\frac\sqrt{2}{2}` ? String.raw`\frac{\sqrt{2}}{2}` : arcSource
    const end = index + token.length
    // 把紧贴行内公式的一对括号及其后的标点交给同一个换行单元。
    const left = text[index - 1]
    const paired = !block && ((left === '（' && text[end] === '）') || (left === '(' && text[end] === ')'))
    const start = paired ? index - 1 : index
    if (start > cursor) nodes.push(...renderPlainText(unescapePlainText(text.slice(cursor, start)), `t-${cursor}`))
    cursor = end
    if (block) {
      nodes.push(<QuestionMath block key={index}><BlockMath math={source} renderError={() => <code>{token}</code>} /></QuestionMath>)
    } else {
      const formula = <InlineMath math={source} renderError={() => <code>{token}</code>} />
      if (paired) {
        cursor += /[，。；：、！？,.;:!?]/.test(text[end + 1] ?? '') ? 2 : 1
        nodes.push(<QuestionMath phrase key={index}>{left}{formula}{text.slice(end, cursor)}</QuestionMath>)
      } else {
        nodes.push(<QuestionMath key={index}>{formula}</QuestionMath>)
      }
    }
  }
  if (cursor < text.length) nodes.push(...renderPlainText(unescapePlainText(text.slice(cursor)), `t-${cursor}`))
  return nodes
}

type AllowedInlineTag = 'u' | 'i' | 'sup' | 'sub'
const ALLOWED_INLINE_TAG_RE = /<(\/?)(u|i|sup|sub)>/g
const MAX_INLINE_TAG_DEPTH = 16

function createInlineTagElement(tag: AllowedInlineTag, key: string, children: ReactNode[]): ReactNode {
  switch (tag) {
    case 'u':
      return <u key={key}>{children}</u>
    case 'i':
      return <i key={key}>{children}</i>
    case 'sup':
      return <sup key={key}>{children}</sup>
    case 'sub':
      return <sub key={key}>{children}</sub>
  }
}

/** 仅对无属性的 u/i/sup/sub 做白名单渲染，不使用 dangerouslySetInnerHTML；带属性、未闭合或其他标签原样保留。 */
function renderPlainText(value: string, keyPrefix: string): ReactNode[] {
  if (!value.includes('<')) return [value]

  interface Frame {
    tag: AllowedInlineTag
    openRaw: string
    children: ReactNode[]
  }

  const root: ReactNode[] = []
  const stack: Frame[] = []
  let cursor = 0
  let elementSeq = 0

  const currentChildren = () => (stack.length > 0 ? stack[stack.length - 1].children : root)

  for (const match of value.matchAll(ALLOWED_INLINE_TAG_RE)) {
    const start = match.index
    const raw = match[0]
    const isClosing = match[1] === '/'
    const tag = match[2] as AllowedInlineTag

    if (start > cursor) currentChildren().push(value.slice(cursor, start))
    cursor = start + raw.length

    if (!isClosing) {
      if (stack.length >= MAX_INLINE_TAG_DEPTH) {
        currentChildren().push(raw)
      } else {
        stack.push({ tag, openRaw: raw, children: [] })
      }
      continue
    }

    let matchIndex = -1
    for (let idx = stack.length - 1; idx >= 0; idx -= 1) {
      if (stack[idx].tag === tag) {
        matchIndex = idx
        break
      }
    }
    if (matchIndex === -1) {
      currentChildren().push(raw)
      continue
    }

    // 拆回未闭合的中间层为字面文本，确保外层合法配对不被错位吞掉。
    while (stack.length - 1 > matchIndex) {
      const unclosed = stack.pop()
      if (unclosed) currentChildren().push(unclosed.openRaw, ...unclosed.children)
    }
    const frame = stack.pop()
    if (frame) {
      currentChildren().push(createInlineTagElement(frame.tag, `${keyPrefix}-${elementSeq++}`, frame.children))
    }
  }

  if (cursor < value.length) currentChildren().push(value.slice(cursor))

  while (stack.length > 0) {
    const unclosed = stack.pop()
    if (unclosed) currentChildren().push(unclosed.openRaw, ...unclosed.children)
  }

  return root
}

// 还原 OCR 转义过的填空下划线。
function unescapePlainText(value: string): string {
  // OCR Markdown 将填空线写成 \_\_\_\_；这些反斜杠只用于 Markdown 转义。
  return value.replace(/\\_/g, '_')
}

// 兼容三种选项形态：字符串数组、{ label, text } 数组、{ A: "..." } 映射。
export function optionEntries(value: unknown): Array<[string, string]> {
  const options = optionArray(value)
  if (options) {
    return options.flatMap((item, index) => {
      if (typeof item === 'string') {
        return [[String.fromCharCode(65 + index), item] as [string, string]]
      }
      if (!item || typeof item !== 'object' || Array.isArray(item)) return []
      const record = item as Record<string, unknown>
      if (typeof record.text !== 'string') return []
      const label = typeof record.label === 'string' && record.label
        ? record.label
        : String.fromCharCode(65 + index)
      return [[label, record.text] as [string, string]]
    })
  }
  if (!value || typeof value !== 'object') return []
  const record = value as Record<string, unknown>
  return Object.entries(record).flatMap(([label, content]) =>
    typeof content === 'string' || typeof content === 'number'
      ? [[label, String(content)] as [string, string]]
      : [],
  )
}
