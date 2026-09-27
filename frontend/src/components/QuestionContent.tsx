import { memo, type ReactNode, useMemo } from 'react'
import { BlockMath, InlineMath } from 'react-katex'


export const QuestionContent = memo(function QuestionContent({
  text,
  className = '',
}: {
  text: string
  className?: string
}) {
  const nodes = useMemo(() => renderMath(text), [text])
  return <div className={`whitespace-pre-wrap ${className}`}>{nodes}</div>
})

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

export interface QuestionFigure {
  artifactId: string
  path: string
}

export function QuestionFigures({
  value,
  resolveUrl,
}: {
  value: unknown
  resolveUrl?: (figure: QuestionFigure) => string
}) {
  const figures = questionFigures(value)
  if (!figures.length) return null

  return (
    <section aria-label="题图" className="mt-4 grid gap-3 sm:grid-cols-2">
      {figures.map((figure, position) => (
        <figure key={`${figure.artifactId}-${position}`} className="overflow-hidden rounded-lg border border-slate-200 bg-slate-50 p-3">
          {resolveUrl ? (
            // eslint-disable-next-line @next/next/no-img-element -- authenticated same-origin artifact is not compatible with the image optimizer.
            <img src={resolveUrl(figure)} alt={`题图 ${figure.path}`} className="max-h-96 w-full object-contain" />
          ) : (
            <div className="flex min-h-28 items-center justify-center text-sm text-slate-500">请在来源 PDF 中查看题图</div>
          )}
          <figcaption className="mt-2 break-all text-xs text-slate-500">{figure.path}</figcaption>
        </figure>
      ))}
    </section>
  )
}

export function questionFigures(value: unknown): QuestionFigure[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((item) => {
    if (!item || typeof item !== 'object') return []
    const record = item as Record<string, unknown>
    if (typeof record.artifact_id !== 'string' || typeof record.path !== 'string') return []
    return [{ artifactId: record.artifact_id, path: record.path }]
  })
}

export interface MathSegment {
  kind: 'text' | 'math'
  text: string
}

/** 公式分词的唯一规则：QuestionContent 渲染与分段编辑器共用，不复制第二份正则。 */
function mathTokenPattern(): RegExp {
  return /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+?\$)/g
}

/**
 * 按渲染规则把一整段来源文本切成文本段和原样保留的公式 token。
 *
 * 参数:
 * text: 候选里的原始字符串（OCR Markdown 与 LaTeX 混排）。
 *
 * 返回:
 * 与 renderMath 同一条分隔规则切出的段落，按原顺序排列；
 * math 段的 text 是含分隔符的原 token，逐字节可直接拼回原字符串；
 * 纯文本给一段 text；空串没有任何段落。
 */
export function splitMathSegments(text: string): MathSegment[] {
  const segments: MathSegment[] = []
  let cursor = 0

  for (const match of text.matchAll(mathTokenPattern())) {
    const index = match.index ?? 0
    if (index > cursor) segments.push({ kind: 'text', text: text.slice(cursor, index) })
    segments.push({ kind: 'math', text: match[0] })
    cursor = index + match[0].length
  }
  if (cursor < text.length) segments.push({ kind: 'text', text: text.slice(cursor) })
  return segments
}

function renderMath(text: string): ReactNode[] {
  const nodes: ReactNode[] = []
  // cursor 是当前段落在原文里的起始位置，同时用作 React key，和改造前一致。
  let cursor = 0

  for (const segment of splitMathSegments(text)) {
    if (segment.kind === 'text') {
      nodes.push(unescapePlainText(segment.text))
      cursor += segment.text.length
      continue
    }
    const token = segment.text
    const block = token.startsWith('$$') || token.startsWith('\\[')
    const delimiterLength = token.startsWith('$') && !token.startsWith('$$') ? 1 : 2
    const source = token.slice(delimiterLength, -delimiterLength)
    nodes.push(
      block ? (
        <BlockMath key={`${cursor}-${token}`} math={source} renderError={() => <code>{token}</code>} />
      ) : (
        <InlineMath key={`${cursor}-${token}`} math={source} renderError={() => <code>{token}</code>} />
      ),
    )
    cursor += token.length
  }
  return nodes
}

function unescapePlainText(value: string): string {
  // OCR Markdown 将填空线写成 \_\_\_\_；这些反斜杠只用于 Markdown 转义。
  return value.replace(/\\_/g, '_')
}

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
