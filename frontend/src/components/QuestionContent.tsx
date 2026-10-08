// 模块职责：前端可复用界面组件（frontend/src/components/QuestionContent.tsx）。
/**
 * 模块职责：题干富文本渲染，负责公式、数据表格、选项与题图的统一展示。
 */

'use client'

import { Fragment, memo, type ReactNode, useMemo, useSyncExternalStore } from 'react'
import { BlockMath, InlineMath } from 'react-katex'

import { mayContainQuestionTable, parseQuestionTables } from '@/lib/question-tables'

// 用 useSyncExternalStore 区分服务端与客户端首帧：服务端先输出纯文本，避免水合不一致。
const subscribeToClient = () => () => {}
const clientSnapshot = () => true
const serverSnapshot = () => false


/** 渲染题干内容：客户端就绪后解析数据表格，并把公式交给 KaTeX 渲染。 */
export const QuestionContent = memo(function QuestionContent({
  text,
  className = '',
}: {
  text: string
  className?: string
}) {
  const clientReady = useSyncExternalStore(subscribeToClient, clientSnapshot, serverSnapshot)
  const nodes = useMemo(() => {
    const blocks = clientReady && mayContainQuestionTable(text) ? parseQuestionTables(text) : null
    if (!blocks) return renderMath(text)
    return blocks.map((block, index) => block.kind === 'text' ? (
      <Fragment key={index}>{renderMath(block.text)}</Fragment>
    ) : (
      <div key={index} role="region" aria-label="题目数据表格" tabIndex={0} className="my-4 max-w-full overflow-x-auto rounded-md border border-slate-200">
        <table className="w-max min-w-full border-collapse text-sm">
          {block.caption ? <caption className="p-2 text-left">{renderMath(block.caption)}</caption> : null}
          <tbody>
            {block.rows.map((row, rowIndex) => (
              <tr key={rowIndex}>
                {row.map((cell, cellIndex) => {
                  const Cell = cell.header ? 'th' : 'td'
                  return (
                    <Cell key={cellIndex} colSpan={cell.colSpan} rowSpan={cell.rowSpan} className={`border border-slate-200 px-3 py-2 align-middle whitespace-nowrap ${cell.header ? 'bg-slate-50 font-semibold' : 'font-normal'} ${cellIndex === 0 ? 'text-left' : 'text-center'}`}>
                      {renderMath(cell.text)}
                    </Cell>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    ))
  }, [text, clientReady])
  return <div className={`min-w-0 whitespace-pre-wrap ${className}`}>{nodes}</div>
})

/** 渲染题目选项列表；解析不出选项时返回 null。 */
export function QuestionOptions({ value }: { value: unknown }) {
  const entries = optionEntries(value)
  if (!entries.length) return null

  return (
    <ol aria-label="题目选项" className="mt-4 space-y-2 rounded-lg bg-slate-50 p-4 text-sm text-slate-800">
      {entries.map(([label, content]) => (
        <li key={label} className="grid grid-cols-[2rem_1fr] gap-2">
          <span className="font-medium">{label}</span>
          <QuestionContent text={content} />
        </li>
      ))}
    </ol>
  )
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

/** 题图引用：制品 ID、访问路径与归属（题干/解答/未分类）。 */
export interface QuestionFigure {
  artifactId: string
  path: string
  role: 'stem' | 'solution' | null
}

/** 渲染题图网格；没有符合 role 的图时返回 null，缺少 resolveUrl 时只显示占位文案。 */
export function QuestionFigures({
  value,
  resolveUrl,
  role,
  label = '题图',
  imageClassName = 'max-h-96 w-full object-contain',
}: {
  value: unknown
  resolveUrl?: (figure: QuestionFigure) => string
  role?: 'stem' | 'solution' | 'unclassified'
  label?: string
  /** 审核预览这类窄栏可以传入更小的显示高度；默认沿用题库详情页的高度。 */
  imageClassName?: string
}) {
  const figures = questionFigures(value)
    .map((figure, position) => ({ figure, position }))
    .filter(({ figure }) => role === undefined || (role === 'unclassified' ? figure.role === null : figure.role === role))
  if (!figures.length) return null

  return (
    <section aria-label={label} className="mt-4 grid gap-3 sm:grid-cols-2">
      {figures.map(({ figure, position }) => {
        const caption = figureCaption(figure.path, position)
        return (
          <figure key={`${figure.artifactId}-${position}`} className="overflow-hidden rounded-lg border border-slate-200 bg-slate-50 p-3">
            {resolveUrl ? (
              // eslint-disable-next-line @next/next/no-img-element -- authenticated same-origin artifact is not compatible with the image optimizer.
              <img src={resolveUrl(figure)} alt={figureImageLabel(caption, figure.path)} className={imageClassName} />
            ) : (
              <div className="flex min-h-28 items-center justify-center text-sm text-slate-500">请在来源 PDF 中查看题图</div>
            )}
            <figcaption title={figure.path} className="mt-2 break-all text-xs text-slate-500">{caption}</figcaption>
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
    if (typeof record.artifact_id !== 'string' || typeof record.path !== 'string') return []
    return [{ artifactId: record.artifact_id, path: record.path, role: record.role === 'stem' || record.role === 'solution' ? record.role : null }]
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
function renderMath(text: string): ReactNode[] {
  const pattern = /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+?\$)/g
  const nodes: ReactNode[] = []
  let cursor = 0

  for (const match of text.matchAll(pattern)) {
    const index = match.index ?? 0
    if (index > cursor) nodes.push(unescapePlainText(text.slice(cursor, index)))
    const token = match[0]
    const block = token.startsWith('$$') || token.startsWith('\\[')
    const delimiterLength = token.startsWith('$') && !token.startsWith('$$') ? 1 : 2
    const source = escapeFillInUnderscores(token.slice(delimiterLength, -delimiterLength))
    nodes.push(
      block ? (
        <BlockMath key={`${index}-${token}`} math={source} renderError={() => <code>{token}</code>} />
      ) : (
        <InlineMath key={`${index}-${token}`} math={source} renderError={() => <code>{token}</code>} />
      ),
    )
    cursor = index + token.length
  }
  if (cursor < text.length) nodes.push(unescapePlainText(text.slice(cursor)))
  return nodes
}

// 还原 OCR 转义过的填空下划线。
function unescapePlainText(value: string): string {
  // OCR Markdown 将填空线写成 \_\_\_\_；这些反斜杠只用于 Markdown 转义。
  return value.replace(/\\_/g, '_')
}

// 兼容三种选项形态：字符串数组、{ label, text } 数组、{ A: "..." } 映射。
function optionEntries(value: unknown): Array<[string, string]> {
  if (Array.isArray(value)) {
    return value.flatMap((item, index) => {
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
  if (Array.isArray(record.options)) return optionEntries(record.options)
  return Object.entries(record).flatMap(([label, content]) =>
    typeof content === 'string' || typeof content === 'number'
      ? [[label, String(content)] as [string, string]]
      : [],
  )
}
