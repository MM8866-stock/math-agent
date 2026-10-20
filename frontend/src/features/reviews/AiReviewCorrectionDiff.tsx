/** 只读修复审计展示：沿用题目公式渲染，完整公式作为差异单元，不解释审核结论。 */

import { QuestionContent } from '@/components/QuestionContent'

/** 公式清单存的是裸 LaTeX，正文则保留其已有分隔符。 */
function formulaText(value: string): string {
  return /\$|\\[[(]/.test(value) ? value : `$${value}$`
}

/** 与 QuestionContent 的四种数学分隔符一致，不能在差异或摘要中截断公式。 */
function textUnits(value: string): string[] {
  const pattern = /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+?\$)/g
  const units: string[] = []
  let cursor = 0
  for (const match of value.matchAll(pattern)) {
    const index = match.index ?? 0
    units.push(...Array.from(value.slice(cursor, index)), match[0])
    cursor = index + match[0].length
  }
  units.push(...Array.from(value.slice(cursor)))
  return units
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
      const value = typeof entry?.text === 'string' ? entry.text || '（空文本）' : '（未提供可读文本）'
      return `${label || `选项条目${index + 1}（无标签）`}：${value}`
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

type DiffPart = { kind: 'same' | 'removed' | 'added'; value: string }

/** 先剥离相同首尾；局部字符 LCS 有固定空间上限，长段替换退回首尾差异，不阻塞页面。 */
function textDiff(before: string, after: string): DiffPart[] {
  const left = textUnits(before)
  const right = textUnits(after)
  let start = 0
  while (start < left.length && start < right.length && left[start] === right[start]) start++
  let end = 0
  while (end < left.length - start && end < right.length - start && left[left.length - end - 1] === right[right.length - end - 1]) end++
  const a = left.slice(start, left.length - end)
  const b = right.slice(start, right.length - end)
  const parts: DiffPart[] = []
  const add = (kind: DiffPart['kind'], value: string) => {
    if (!value) return
    const last = parts[parts.length - 1]
    if (last?.kind === kind) last.value += value
    else parts.push({ kind, value })
  }
  add('same', left.slice(0, start).join(''))
  if ((a.length + 1) * (b.length + 1) <= 40_000) {
    const width = b.length + 1
    const lengths = new Uint32Array((a.length + 1) * width)
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        lengths[i * width + j] = a[i] === b[j]
          ? 1 + lengths[(i + 1) * width + j + 1]
          : Math.max(lengths[(i + 1) * width + j], lengths[i * width + j + 1])
      }
    }
    let i = 0
    let j = 0
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) {
        add('same', a[i++]); j++
      } else if (i < a.length && (j === b.length || lengths[(i + 1) * width + j] >= lengths[i * width + j + 1])) {
        add('removed', a[i++])
      } else add('added', b[j++])
    }
  } else {
    add('removed', a.join(''))
    add('added', b.join(''))
  }
  add('same', end ? left.slice(left.length - end).join('') : '')
  return parts
}

function excerpt(parts: DiffPart[], index: number, compact: boolean): string {
  const part = parts[index]
  if (!compact) return part.value
  const chars = textUnits(part.value)
  if (part.kind !== 'same') return chars.length > 160 ? `${chars.slice(0, 80).join('')}…${chars.slice(-80).join('')}` : part.value
  if (chars.length <= 64) return part.value
  if (index === 0) return `…${chars.slice(-32).join('')}`
  if (index === parts.length - 1) return `${chars.slice(0, 32).join('')}…`
  return `${chars.slice(0, 32).join('')}…${chars.slice(-32).join('')}`
}

function DiffSide({ parts, side, compact }: { parts: DiffPart[]; side: 'before' | 'after'; compact: boolean }) {
  return <div data-diff-side={side} className="whitespace-pre-wrap break-words font-sans text-xs leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto">{parts.map((part, index) => {
    if ((side === 'before' && part.kind === 'added') || (side === 'after' && part.kind === 'removed')) return null
    const content = <QuestionContent text={excerpt(parts, index, compact)} className="inline" />
    if (part.kind === 'removed') return <div key={index} className="inline rounded bg-rose-100 text-rose-950"><del className="decoration-rose-700">{content}</del></div>
    if (part.kind === 'added') return <div key={index} className="inline rounded bg-emerald-100 text-emerald-950"><ins className="decoration-emerald-700">{content}</ins></div>
    return <div key={index} className="inline">{content}</div>
  })}</div>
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

export function AiReviewCorrectionDiff({ field, before, after, historical = false }: { field: string; before: unknown; after: unknown; historical?: boolean }) {
  const figures = field === 'figures' ? figureValues(before, after) : null
  const previous = figures?.before ?? readableCorrectionValue(field, before)
  const next = figures?.after ?? readableCorrectionValue(field, after)
  const parts = textDiff(previous, next)
  const compact = previous.length > 240 || next.length > 240
  const beforeLabel = historical ? '当时修改前' : '修改前'
  const afterLabel = historical ? '当时修改后' : '修改后'
  return <div className="mt-2 space-y-2">
    {figures?.changes.length ? <ul aria-label="配图归属变化" className="space-y-1 text-xs">{figures.changes.map((item) => <li key={item.label}>
      {item.label}：<del className="bg-rose-100 text-rose-950">{item.before}</del> → <ins className="bg-emerald-100 text-emerald-950">{item.after}</ins>
    </li>)}</ul> : null}
    <div className="grid min-w-0 gap-2 sm:grid-cols-2">
      <div className="min-w-0 rounded border border-rose-200 bg-white/80 p-2"><p className="mb-1 text-xs font-medium">{beforeLabel}</p><DiffSide parts={parts} side="before" compact={compact} /></div>
      <div className="min-w-0 rounded border border-emerald-200 bg-white/80 p-2"><p className="mb-1 text-xs font-medium">{afterLabel}</p><DiffSide parts={parts} side="after" compact={compact} /></div>
    </div>
    {compact ? <details className="text-xs">
      <summary className="cursor-pointer">展开完整修改前后内容</summary>
      <p className="mt-2 font-medium">{beforeLabel}（完整）</p><QuestionContent text={previous} className="break-words leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto" />
      <p className="mt-2 font-medium">{afterLabel}（完整）</p><QuestionContent text={next} className="break-words leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto" />
    </details> : null}
  </div>
}
