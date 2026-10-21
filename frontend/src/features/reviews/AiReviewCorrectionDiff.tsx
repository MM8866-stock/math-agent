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
    units.push(...(value.slice(cursor, index).match(/\s+|[^\s]/gu) ?? []), match[0])
    cursor = index + match[0].length
  }
  units.push(...(value.slice(cursor).match(/\s+|[^\s]/gu) ?? []))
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

type DiffPart = { kind: 'same' | 'removed' | 'added'; value: string; next?: string }
type DiffUnit = { key: string; value: string }

/** 只忽略排版：不计算数学等价，也不去掉 text/operatorname 内有意义的空白。 */
function alignmentUnits(value: string): DiffUnit[] {
  const units: DiffUnit[] = []
  const raw = textUnits(value)
  for (const [index, valuePart] of raw.entries()) {
    if (/^\s+$/.test(valuePart)) {
      if (/[A-Za-z0-9]$/.test(raw[index - 1] ?? '') && /^[A-Za-z0-9]/.test(raw[index + 1] ?? '')) {
        units.push({ key: ' ', value: valuePart })
      } else if (units.length) units[units.length - 1].value += valuePart
      continue
    }
    const math = /^(?:\$|\\[[(])/.test(valuePart)
    let key = valuePart
    if (math) {
      const tokens = key.match(/\\[A-Za-z]+|\\[\s\S]|[^\s]/g) ?? []
      const commands = tokens.filter((token) => token.startsWith('\\'))
      const safe = new Set(['\\frac', '\\dfrac', '\\tfrac', '\\left', '\\right', '\\leq', '\\geq', '\\leqslant', '\\geqslant', '\\le', '\\ge', '\\infty', '\\therefore', '\\sqrt', '\\cdot', '\\times', '\\div', '\\pm', '\\mp'])
      // 仅在已知数学命令环境内消除单原子叠印，不合并命令 token 或复合组。
      const normalized: string[] = []
      let atomicOnly = true
      for (let i = 0; i < tokens.length; i++) {
        if (tokens[i] !== '\\pmb') normalized.push(tokens[i])
        else if (tokens[i + 1] === '{' && /^[A-Za-z0-9]$/.test(tokens[i + 2] ?? '') && tokens[i + 3] === '}') {
          normalized.push(tokens[i + 2]); i += 3
        } else atomicOnly = false
      }
      if (!valuePart.includes('%') && atomicOnly && commands.every((command) => command === '\\pmb' || safe.has(command))) key = JSON.stringify(normalized)
      // 文本、宏和未知命令保留原 key，宁可提示排版差异也不吞真实语义。
    }
    units.push({ key, value: valuePart })
  }
  return units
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
          reversed.push({ kind: 'same', value: a[--x].value, next: b[--y].value })
        }
        if (depth === 0) break
        if (x === px) reversed.push({ kind: 'added', value: b[--y].value })
        else reversed.push({ kind: 'removed', value: a[--x].value })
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
  const left = alignmentUnits(before)
  const right = alignmentUnits(after)
  let start = 0
  while (start < left.length && start < right.length && left[start].key === right[start].key) start++
  let end = 0
  while (end < left.length - start && end < right.length - start && left[left.length - end - 1].key === right[right.length - end - 1].key) end++
  const a = left.slice(start, left.length - end)
  const b = right.slice(start, right.length - end)
  const parts: DiffPart[] = []
  const add = (kind: DiffPart['kind'], value: string, next?: string) => {
    if (!value) return
    const last = parts[parts.length - 1]
    if (last?.kind === kind) {
      last.value += value
      if (kind === 'same') last.next = (last.next ?? '') + (next ?? value)
    } else parts.push({ kind, value, ...(kind === 'same' ? { next: next ?? value } : {}) })
  }
  const middle = middleDiff(a, b)
  if (!middle) return null
  add('same', left.slice(0, start).map((unit) => unit.value).join(''), right.slice(0, start).map((unit) => unit.value).join(''))
  for (const part of middle) add(part.kind, part.value, part.next)
  add('same', end ? left.slice(left.length - end).map((unit) => unit.value).join('') : '', end ? right.slice(right.length - end).map((unit) => unit.value).join('') : '')
  return parts
}

function excerpt(parts: DiffPart[], index: number, compact: boolean, side: 'before' | 'after'): string {
  const original = parts[index]
  const part = { ...original, value: side === 'after' && original.kind === 'same' ? original.next ?? original.value : original.value }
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
    const content = <QuestionContent text={excerpt(parts, index, compact, side)} className="inline" />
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
  const compact = previous.length > 160 || next.length > 160
  const hasChanges = parts?.some((part) => part.kind !== 'same')
  const beforeLabel = historical ? '当时修改前' : '修改前'
  const afterLabel = historical ? '当时修改后' : '修改后'
  return <div className="mt-2 space-y-2">
    {figures?.changes.length ? <ul aria-label="配图归属变化" className="space-y-1 text-xs">{figures.changes.map((item) => <li key={item.label}>
      {item.label}：<del className="bg-rose-100 text-rose-950">{item.before}</del> → <ins className="bg-emerald-100 text-emerald-950">{item.after}</ins>
    </li>)}</ul> : null}
    <p className="text-xs text-slate-600">仅高亮文字和数学符号变化；公式空格、加粗等排版差异不标色，原始内容见完整记录。</p>
    {!parts ? <p className="text-xs text-amber-800">内容变化较大，无法可靠逐处对齐；请展开完整记录核对，未将整段标为修改。</p> : !hasChanges ? <p className="text-xs">无文字或数学符号变化，仅有排版调整。</p> : null}
    {parts && hasChanges ? <div className="grid min-w-0 gap-2 sm:grid-cols-2">
      <div className="min-w-0 rounded border border-rose-200 bg-white/80 p-2"><p className="mb-1 text-xs font-medium">{beforeLabel}</p><DiffSide parts={parts} side="before" compact={compact} /></div>
      <div className="min-w-0 rounded border border-emerald-200 bg-white/80 p-2"><p className="mb-1 text-xs font-medium">{afterLabel}</p><DiffSide parts={parts} side="after" compact={compact} /></div>
    </div> : null}
    {compact || !parts || !hasChanges ? <details className="text-xs">
      <summary className="cursor-pointer">展开完整修改前后内容</summary>
      <p className="mt-2 font-medium">{beforeLabel}（完整）</p><QuestionContent text={previous} className="break-words leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto" />
      <p className="mt-2 font-medium">{afterLabel}（完整）</p><QuestionContent text={next} className="break-words leading-6 [&_.katex-display]:max-w-full [&_.katex-display]:overflow-x-auto" />
    </details> : null}
  </div>
}
