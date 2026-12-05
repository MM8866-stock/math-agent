/** 只读修复审计展示：沿用题目公式渲染，完整公式作为差异单元，不解释审核结论。 */

import { memo, useMemo } from 'react'
import { InlineMath } from 'react-katex'

import { QuestionContent } from '@/components/QuestionContent'

import { correctionComparisonUnits, correctionTextSegments, correctionTextUnits, type CorrectionComparisonUnit } from './correction-comparison'

/** 公式清单存的是裸 LaTeX，正文则保留其已有分隔符。 */
function formulaText(value: string): string {
  return /\$|\\[[(]/.test(value) ? value : `$${value}$`
}

/** 仅补齐当前差异的跨行美元渲染；普通内容继续沿用 QuestionContent，不改写原始字符串。 */
function CorrectionContent({ text, className = '' }: { text: string; className?: string }) {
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

type DiffPart = { kind: 'same' | 'removed' | 'added'; value: string; next?: string }
type DiffUnit = CorrectionComparisonUnit

/** 格式空白与内容分开回放，既保真也不让空白进入删除/新增高亮。 */
function unitParts(unit: DiffUnit, next?: DiffUnit, kind: 'removed' | 'added' = 'removed'): DiffPart[] {
  const leading: DiffPart = { kind: 'same', value: kind === 'removed' ? unit.leading : '', next: kind === 'added' ? unit.leading : '' }
  return next ? [{ kind: 'same', value: unit.leading + unit.value, next: next.leading + next.value }]
    : [leading, { kind, value: unit.value }]
}

function originalUnits(units: DiffUnit[]): string {
  return units.map((unit) => unit.leading + unit.value).join('')
}

/** Myers 以编辑距离而非全文乘积计费；多处分散小改不会退化为整段删除/新增。 */
function middleDiff(a: DiffUnit[], b: DiffUnit[]): DiffPart[] | null {
  const trace: Map<number, number>[] = []
  const frontier = new Map<number, number>([[1, 0]])
  let work = 0
  for (let d = 0; d <= Math.min(a.length + b.length, 512); d++) {
    trace.push(new Map(frontier))
    for (let k = -d; k <= d; k += 2) {
      if (++work > 300_000) break
      let x = k === -d || (k !== d && (frontier.get(k - 1) ?? -1) < (frontier.get(k + 1) ?? -1))
        ? frontier.get(k + 1) ?? 0 : (frontier.get(k - 1) ?? 0) + 1
      let y = x - k
      while (x < a.length && y < b.length && a[x].key === b[y].key) { x++; y++; work++ }
      frontier.set(k, x)
      if (x < a.length || y < b.length) continue
      const reversed: DiffPart[] = []
      for (let depth = d; depth >= 0; depth--) {
        const previous = trace[depth]
        const diagonal = x - y
        const from = diagonal === -depth || (diagonal !== depth && (previous.get(diagonal - 1) ?? -1) < (previous.get(diagonal + 1) ?? -1))
          ? diagonal + 1 : diagonal - 1
        const px = previous.get(from) ?? 0
        const py = px - from
        while (x > px && y > py) {
          reversed.push(...unitParts(a[--x], b[--y]).reverse())
        }
        if (depth === 0) break
        if (x === px) reversed.push(...unitParts(b[--y], undefined, 'added').reverse())
        else reversed.push(...unitParts(a[--x]).reverse())
      }
      return reversed.reverse()
    }
    if (work > 300_000) break
  }
  // 不确定的对齐不能伪装成整段差异。
  return null
}

/** 保留完整数学单元；纯排版空白不挤占默认差异窗口，原文仍可完整展开核对。 */
function textDiff(before: string, after: string): DiffPart[] | null {
  const left = correctionComparisonUnits(before)
  const right = correctionComparisonUnits(after)
  let start = 0
  while (start < left.length && start < right.length && left[start].key === right[start].key) start++
  let end = 0
  while (end < left.length - start && end < right.length - start && left[left.length - end - 1].key === right[right.length - end - 1].key) end++
  const a = left.slice(start, left.length - end)
  const b = right.slice(start, right.length - end)
  const parts: DiffPart[] = []
  const add = (kind: DiffPart['kind'], value: string, next?: string) => {
    if (!value && !(kind === 'same' && next)) return
    const last = parts[parts.length - 1]
    if (last?.kind === kind) {
      last.value += value
      if (kind === 'same') last.next = (last.next ?? '') + (next ?? value)
    } else parts.push({ kind, value, ...(kind === 'same' ? { next: next ?? value } : {}) })
  }
  const middle = middleDiff(a, b)
  if (!middle) return null
  add('same', originalUnits(left.slice(0, start)), originalUnits(right.slice(0, start)))
  for (const part of middle) add(part.kind, part.value, part.next)
  add('same', end ? originalUnits(left.slice(left.length - end)) : '', end ? originalUnits(right.slice(right.length - end)) : '')
  return parts
}

function excerpt(parts: DiffPart[], index: number, compact: boolean, side: 'before' | 'after'): string {
  const original = parts[index]
  const part = { ...original, value: side === 'after' && original.kind === 'same' ? original.next ?? original.value : original.value }
  if (!compact) return part.value
  const chars = correctionTextUnits(part.value)
  if (part.kind !== 'same') return chars.length > 160 ? `${chars.slice(0, 80).join('')}…${chars.slice(-80).join('')}` : part.value
  if (chars.length <= 64) return part.value
  if (index === 0) return `…${chars.slice(-32).join('')}`
  if (index === parts.length - 1) return `${chars.slice(0, 32).join('')}…`
  return `${chars.slice(0, 32).join('')}…${chars.slice(-32).join('')}`
}

function DiffSide({ parts, side, compact }: { parts: DiffPart[]; side: 'before' | 'after'; compact: boolean }) {
  return <div data-diff-side={side} className="whitespace-pre-wrap break-words font-sans text-xs leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto">{parts.map((part, index) => {
    if ((side === 'before' && part.kind === 'added') || (side === 'after' && part.kind === 'removed')) return null
    const content = <CorrectionContent text={excerpt(parts, index, compact, side)} className="inline" />
    if (part.kind === 'removed') return <div key={index} className="inline rounded bg-rose-100 text-rose-950"><del className="no-underline">{content}</del></div>
    if (part.kind === 'added') return <div key={index} className="inline rounded bg-emerald-100 text-emerald-950"><ins className="no-underline">{content}</ins></div>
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

export const AiReviewCorrectionDiff = memo(function AiReviewCorrectionDiff({
  field,
  before,
  after,
  historical = false,
}: {
  field: string
  before: unknown
  after: unknown
  historical?: boolean
}) {
  const { figures, previous, next, parts, compact, hasChanges } = useMemo(() => {
    const nextFigures = field === 'figures' ? figureValues(before, after) : null
    const prevText = nextFigures?.before ?? readableCorrectionValue(field, before)
    const nextText = nextFigures?.after ?? readableCorrectionValue(field, after)
    const diffParts = textDiff(prevText, nextText)
    return {
      figures: nextFigures,
      previous: prevText,
      next: nextText,
      parts: diffParts,
      compact: prevText.length > 160 || nextText.length > 160,
      hasChanges: diffParts?.some((part) => part.kind !== 'same'),
    }
  }, [field, before, after])
  const beforeLabel = historical ? '当时修改前' : '修改前'
  const afterLabel = historical ? '当时修改后' : '修改后'
  return <div className="mt-2 space-y-2">
    {figures?.changes.length ? <ul aria-label="配图归属变化" className="space-y-1 text-xs">{figures.changes.map((item) => <li key={item.label}>
      {item.label}：<del className="bg-rose-100 text-rose-950 line-through">{item.before}</del> → <ins className="bg-emerald-100 text-emerald-950 no-underline">{item.after}</ins>
    </li>)}</ul> : null}
    <p className="text-xs text-slate-600">仅高亮实际文字、符号和标点增删；空白、标点字宽和可确认的公式排版差异不标色，原始内容见完整记录。</p>
    {!parts ? <p className="text-xs text-amber-800">内容变化较大，无法可靠逐处对齐；请展开完整记录核对，未将整段标为修改。</p> : !hasChanges ? <p className="text-xs">无文字或数学符号变化，仅有排版调整。</p> : null}
    {parts && hasChanges ? <div className="grid min-w-0 gap-2 sm:grid-cols-2">
      <div className="min-w-0 rounded border border-rose-200 bg-white/80 p-2"><p className="mb-1 text-xs font-medium">{beforeLabel}</p><DiffSide parts={parts} side="before" compact={compact} /></div>
      <div className="min-w-0 rounded border border-emerald-200 bg-white/80 p-2"><p className="mb-1 text-xs font-medium">{afterLabel}</p><DiffSide parts={parts} side="after" compact={compact} /></div>
    </div> : null}
    {compact || !parts || !hasChanges ? <details className="text-xs">
      <summary className="cursor-pointer">展开完整修改前后内容</summary>
      <p className="mt-2 font-medium">{beforeLabel}（完整）</p><CorrectionContent text={previous} className="break-words leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto" />
      <p className="mt-2 font-medium">{afterLabel}（完整）</p><CorrectionContent text={next} className="break-words leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto" />
    </details> : null}
  </div>
})
