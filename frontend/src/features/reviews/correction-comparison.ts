/** 审核差异专用的只读比较表示；任何规范化结果都不能用作保存正文。 */
import katex from 'katex'

export type CorrectionTextSegment =
  | { kind: 'text'; value: string }
  | { kind: 'math'; value: string; source: string; multilineDollar: boolean }

export type CorrectionComparisonUnit = { key: string; value: string; leading: string }
export type CorrectionDiffPart = { kind: 'same' | 'removed' | 'added'; value: string; next?: string }
export type DuplicateStemMatch = { kept: string; deleted: string }

/** 只识别词法分隔符，不在转义字符或 verb 的字面内容中结束数学单元。 */
export function correctionTextSegments(value: string): CorrectionTextSegment[] {
  const segments: CorrectionTextSegment[] = []
  let plainStart = 0
  let cursor = 0
  while (cursor < value.length) {
    const opener = value[cursor] === '$' ? (value[cursor + 1] === '$' ? '$$' : '$')
      : value[cursor] === '\\' && /[[(]/.test(value[cursor + 1] ?? '') ? value.slice(cursor, cursor + 2) : ''
    if (!opener) { cursor += value[cursor] === '\\' ? 2 : 1; continue }
    const closer = opener === '\\[' ? '\\]' : opener === '\\(' ? '\\)' : opener
    let end = cursor + opener.length
    while (end < value.length && !value.startsWith(closer, end)) {
      const verb = value[end] === '\\' ? /^\\verb\*?([^A-Za-z\s])/.exec(value.slice(end)) : null
      if (verb) {
        const close = value.indexOf(verb[1], end + verb[0].length)
        if (close !== -1) { end = close + 1; continue }
      }
      end += value[end] === '\\' ? 2 : 1
    }
    if (end >= value.length || end === cursor + opener.length) { cursor += opener.length; continue }
    if (cursor > plainStart) segments.push({ kind: 'text', value: value.slice(plainStart, cursor) })
    const source = value.slice(cursor + opener.length, end)
    segments.push({ kind: 'math', value: value.slice(cursor, end + closer.length), source, multilineDollar: opener === '$' && /[\r\n]/.test(source) })
    cursor = end + closer.length
    plainStart = cursor
  }
  if (plainStart < value.length) segments.push({ kind: 'text', value: value.slice(plainStart) })
  return segments
}

/** 摘要与对齐使用同一个分段器，跨行美元公式仍是完整单元。 */
export function correctionTextUnits(value: string): string[] {
  return correctionTextSegments(value).flatMap((segment) => segment.kind === 'math' ? [segment.value] : segment.value.match(/\s+|[^\s]/gu) ?? [])
}

type MathToken = { kind: 'word' | 'symbol' | 'opaque'; value: string }

// 这些语法会定义/展开用户宏，或消费非数学原始字符串；不能凭渲染结果猜测其语义。
const RAW_SYNTAX = /^\\(?:[egx]?def|let|futurelet|global|long|outer|newcommand|renewcommand|providecommand|newenvironment|renewenvironment|catcode|csname|endcsname|expandafter|noexpand|html[A-Za-z]*|href|url|includegraphics|tag|label|ref|colorbox|fcolorbox|mathchoice|mathpalette)$/
const TEXT_ARGUMENT = /^\\(?:text[A-Za-z]*|operatorname|mbox|hbox|fbox)$/
const FIXED_SPACING = new Set(['\\,', '\\:', '\\;', '\\!', '\\>', '\\ ', '\\space', '\\nobreakspace', '\\thinspace', '\\medspace', '\\thickspace', '\\negthinspace', '\\negmedspace', '\\negthickspace', '\\enspace', '\\enskip', '\\quad', '\\qquad', '~'])
const DIMENSION_SPACING = new Set(['\\hspace', '\\kern', '\\mkern', '\\hskip', '\\mskip'])
const DELIMITER_SIZE = /^\\(?:left|right|middle|[bB]ig{1,2}[lrm]?)$/
const VISIBLE_DELIMITER = /^(?:[()[\]|/<>]|\\(?:[{}|]|langle|rangle|lbrace|rbrace|lvert|rvert|lVert|rVert|vert|Vert|lfloor|rfloor|lceil|rceil|backslash|uparrow|downarrow|updownarrow|Uparrow|Downarrow|Updownarrow))$/

function groupEnd(source: string, start: number): number {
  if (source[start] !== '{') return -1
  let depth = 0
  for (let cursor = start; cursor < source.length; cursor++) {
    if (source[cursor] === '\\') { cursor++; continue }
    if (source[cursor] === '{') depth++
    if (source[cursor] === '}' && --depth === 0) return cursor + 1
  }
  return -1
}

/** 控制序列先分词再丢数学空白；绝不把 sin + x 拼成 sinx。文本组逐字保留。 */
function mathTokens(source: string): MathToken[] | null {
  const tokens: MathToken[] = []
  let cursor = 0
  while (cursor < source.length) {
    if (/\s/.test(source[cursor])) { cursor++; continue }
    if (source[cursor] === '%') return null
    if (source[cursor] !== '\\') {
      const point = String.fromCodePoint(source.codePointAt(cursor) ?? 0)
      tokens.push({ kind: 'symbol', value: point }); cursor += point.length; continue
    }
    const match = /^\\(?:[A-Za-z]+|[\s\S])/.exec(source.slice(cursor))
    if (!match || RAW_SYNTAX.test(match[0])) return null
    const command = match[0]
    cursor += command.length
    if (command === '\\verb') {
      if (source[cursor] === '*') cursor++
      const delimiter = source[cursor]
      if (!delimiter || /[A-Za-z\s]/.test(delimiter)) return null
      const end = source.indexOf(delimiter, cursor + 1)
      if (end === -1) return null
      tokens.push({ kind: 'opaque', value: source.slice(cursor - command.length - (source[cursor - 1] === '*' ? 1 : 0), end + 1) })
      cursor = end + 1
      continue
    }
    tokens.push({ kind: /^[\\][A-Za-z]+$/.test(command) ? 'word' : 'symbol', value: command })
    if (TEXT_ARGUMENT.test(command) || command === '\\color' || command === '\\textcolor') {
      while (/\s/.test(source[cursor] ?? '') && cursor < source.length) cursor++
      if (command === '\\operatorname' && source[cursor] === '*') { tokens.push({ kind: 'symbol', value: '*' }); cursor++ }
      while (/\s/.test(source[cursor] ?? '') && cursor < source.length) cursor++
      const end = groupEnd(source, cursor)
      if (end === -1) return null
      tokens.push({ kind: 'opaque', value: source.slice(cursor, end) })
      cursor = end
    }
  }
  return tokens
}

/** 可解析的标准数学命令无需再维护符号白名单；未知命令/无效式始终原样比较。 */
function mathml(source: string): string | null {
  try {
    return katex.renderToString(source, { output: 'mathml', throwOnError: true, trust: false, strict: 'ignore', maxExpand: 1000 })
      .replace(/<annotation encoding="application\/x-tex">[\s\S]*?<\/annotation>/g, '')
  } catch { return null }
}

function tokenSource(tokens: MathToken[]): string {
  return tokens.map((token) => token.value + (token.kind === 'word' ? ' ' : '')).join('')
}

/** 仅用于确认 spacing 删除未改变参数/上下标绑定，不作为公式内容的比较 key。 */
function withoutMathmlSpacing(value: string): string {
  return value.replace(/<mspace width="[^"]*"\s*\/>/g, '').replace(/<mtext>[\s\u00a0\u2000-\u200b\u2060-\u2064]*<\/mtext>/g, '')
}

function spacingEnd(tokens: MathToken[], index: number): number {
  const token = tokens[index].value
  if (FIXED_SPACING.has(token)) return index + 1
  if (!DIMENSION_SPACING.has(token)) return index
  // 只消费标准数值长度，不展开宏、不解析伸缩胶或其他未确认的参数语法。
  let end = index + 1
  const braced = tokens[end]?.value === '{'
  if (braced) end++
  let dimension = ''
  while (end < tokens.length && /^[+\-\d.a-z]$/.test(tokens[end].value)) {
    dimension += tokens[end++].value
    if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:em|ex|mu|pt|mm|cm|in|bp|pc|dd|cc|sp)$/.test(dimension)) continue
    return !braced ? end : tokens[end]?.value === '}' ? end + 1 : index
  }
  return index
}

function mathComparisonKey(source: string): string | null {
  const tokens = mathTokens(source)
  if (!tokens) return null
  const original = mathml(source)
  // 同时防止漏认的字符串参数在去空白时改变含义；text/operatorname/verb 仍由词法原样保护。
  if (!original || original !== mathml(tokenSource(tokens))) return null
  const spaced: MathToken[] = []
  for (let index = 0; index < tokens.length;) {
    const end = spacingEnd(tokens, index)
    if (end > index) index = end
    else spaced.push(tokens[index++])
  }
  let normalized = tokens
  if (spaced.length !== tokens.length) {
    const candidate = mathml(tokenSource(spaced))
    if (candidate && withoutMathmlSpacing(original) === withoutMathmlSpacing(candidate)) normalized = spaced
  }
  const result: MathToken[] = []
  for (let index = 0; index < normalized.length; index++) {
    const token = normalized[index]
    // 保留实际括号；不可见的 left./right.、未知尺寸参数不作猜测。
    if (DELIMITER_SIZE.test(token.value) && VISIBLE_DELIMITER.test(normalized[index + 1]?.value ?? '')) continue
    if (token.value === '\\dfrac' || token.value === '\\tfrac') { result.push({ kind: 'word', value: '\\frac' }); continue }
    // 仅兼容已有的单原子叠印噪声；复合组、mathbf/boldsymbol 的向量语义不动。
    if (token.value === '\\pmb' && normalized[index + 1]?.value === '{' && /^[A-Za-z0-9]$/.test(normalized[index + 2]?.value ?? '') && normalized[index + 3]?.value === '}') {
      result.push(normalized[index + 2]); index += 3; continue
    }
    result.push(token)
  }
  return JSON.stringify(result.map((token) => [token.kind, token.value]))
}

const SIMPLE_MATH_TOKEN = /^[A-Za-z0-9+\-\u2212=<>()[\],./|:]$/

/** 仅当公式只由最基础的 ASCII 数学字符与减号组成时，才允许与纯文本等价。 */
function simpleMathUnitKeys(source: string): string[] | null {
  const tokens = mathTokens(source)
  if (!tokens?.length) return null
  if (!tokens.every((token) => token.kind === 'symbol' && SIMPLE_MATH_TOKEN.test(token.value))) return null
  const original = mathml(source)
  if (!original || original !== mathml(tokenSource(tokens))) return null
  return tokens.map((token) => `raw:${textComparisonKey(token.value)}`)
}

/**
 * 仅折叠 Unicode <wide> 对应的 ASCII 标点字宽与减号（U+2212），不做全文 NFKC。
 * “。”与“.”、冒号与 ∴、上下标/圈号等不同符号不等价；数学源码不走此分支。
 * 只生成比较键，原始字形与两侧全文始终保留。
 */
function textComparisonKey(value: string): string {
  return value
    .replace(/\u2212/g, '-')
    .replace(/[！-／：-＠［-｀｛-～]/gu, (point) => String.fromCharCode(point.charCodeAt(0) - 0xFEE0))
}

/** 被忽略的空白独立挂在下一单元前，不能跟真实修改一起落进 del/ins。 */
export function correctionComparisonUnits(value: string): CorrectionComparisonUnit[] {
  const raw = correctionTextSegments(value).flatMap<CorrectionTextSegment>((segment) => segment.kind === 'math' ? [segment] : (segment.value.match(/\s+|[^\s]/gu) ?? []).map((item) => ({ kind: 'text' as const, value: item })))
  const units: CorrectionComparisonUnit[] = []
  let leading = ''
  for (const [index, segment] of raw.entries()) {
    if (segment.kind === 'text' && /^\s+$/.test(segment.value)) {
      const previous = raw[index - 1]
      const next = raw[index + 1]
      const wordEnd = previous?.kind === 'text' && /[\p{L}\p{N}\p{M}]$/u.test(previous.value) && !/\p{Script=Han}$/u.test(previous.value)
      const wordStart = next?.kind === 'text' && /^[\p{L}\p{N}\p{M}]/u.test(next.value) && !/^\p{Script=Han}/u.test(next.value)
      if (!wordEnd || !wordStart) { leading += segment.value; continue }
      units.push({ key: 'word-space', value: segment.value, leading })
    } else {
      const math = segment.kind === 'math' ? mathComparisonKey(segment.source) : null
      const text = segment.kind === 'text' ? textComparisonKey(segment.value) : segment.value
      units.push({ key: math === null ? `raw:${text}` : `math:${math}`, value: segment.value, leading })
    }
    leading = ''
  }
  // 尾部空白也保真，并为纯空白内容提供一个可配对的无内容单元。
  units.push({ key: 'end', value: '', leading })
  return units
}

function atomKeys(value: string): string[] {
  const keys: string[] = []
  for (const unit of correctionComparisonUnits(value)) {
    if (unit.key === 'end') continue
    if (unit.key.startsWith('math:')) {
      const segment = correctionTextSegments(unit.value)[0]
      const simple = segment?.kind === 'math' ? simpleMathUnitKeys(segment.source) : null
      if (simple) { keys.push(...simple); continue }
    }
    keys.push(unit.key)
  }
  return keys
}

function keysEqual(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((key, index) => key === b[index])
}

/** 格式空白与内容分开回放，既保真也不让空白进入删除/新增高亮。 */
function unitParts(unit: CorrectionComparisonUnit, next?: CorrectionComparisonUnit, kind: 'removed' | 'added' = 'removed'): CorrectionDiffPart[] {
  const leading: CorrectionDiffPart = { kind: 'same', value: kind === 'removed' ? unit.leading : '', next: kind === 'added' ? unit.leading : '' }
  return next ? [{ kind: 'same', value: unit.leading + unit.value, next: next.leading + next.value }]
    : [leading, { kind, value: unit.value }]
}

function originalUnits(units: CorrectionComparisonUnit[]): string {
  return units.map((unit) => unit.leading + unit.value).join('')
}

/** Myers 以编辑距离而非全文乘积计费；多处分散小改不会退化为整段删除/新增。 */
function middleDiff(a: CorrectionComparisonUnit[], b: CorrectionComparisonUnit[]): CorrectionDiffPart[] | null {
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
      const reversed: CorrectionDiffPart[] = []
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

function appendPart(parts: CorrectionDiffPart[], kind: CorrectionDiffPart['kind'], value: string, next?: string) {
  if (!value && !(kind === 'same' && next)) return
  const last = parts[parts.length - 1]
  if (last?.kind === kind) {
    last.value += value
    if (kind === 'same') last.next = (last.next ?? '') + (next ?? value)
  } else {
    parts.push({ kind, value, ...(kind === 'same' ? { next: next ?? value } : {}) })
  }
}

/** 将纯文本与简单公式等价的连续替换折为 same；整段替换不等价则保守保留。 */
function foldEquivalentReplacements(raw: CorrectionDiffPart[]): CorrectionDiffPart[] {
  const folded: CorrectionDiffPart[] = []
  for (let index = 0; index < raw.length; index++) {
    const current = raw[index]
    const next = raw[index + 1]
    const afterNext = raw[index + 2]
    if (current.kind === 'removed' && next?.kind === 'added' && keysEqual(atomKeys(current.value), atomKeys(next.value))) {
      appendPart(folded, 'same', current.value, next.value)
      index += 1
      continue
    }
    if (
      current.kind === 'removed'
      && next?.kind === 'same' && !next.value && /^\s+$/.test(next.next ?? '')
      && afterNext?.kind === 'added'
      && keysEqual(atomKeys(current.value), atomKeys(afterNext.value))
    ) {
      appendPart(folded, 'same', current.value, (next.next ?? '') + afterNext.value)
      index += 2
      continue
    }
    appendPart(folded, current.kind, current.value, current.next)
  }
  return folded
}

/** 保留完整数学单元；纯排版空白不挤占差异窗口，并折叠纯文本与简单公式的等价替换。 */
export function correctionDiffParts(before: string, after: string): CorrectionDiffPart[] | null {
  const left = correctionComparisonUnits(before)
  const right = correctionComparisonUnits(after)
  let start = 0
  while (start < left.length && start < right.length && left[start].key === right[start].key) start++
  let end = 0
  while (end < left.length - start && end < right.length - start && left[left.length - end - 1].key === right[right.length - end - 1].key) end++
  const middle = middleDiff(left.slice(start, left.length - end), right.slice(start, right.length - end))
  if (!middle) return null
  const parts: CorrectionDiffPart[] = []
  appendPart(parts, 'same', originalUnits(left.slice(0, start)), originalUnits(right.slice(0, start)))
  for (const part of middle) appendPart(parts, part.kind, part.value, part.next)
  appendPart(parts, 'same', end ? originalUnits(left.slice(left.length - end)) : '', end ? originalUnits(right.slice(right.length - end)) : '')
  return foldEquivalentReplacements(parts)
}

const QUESTION_PREFIX_RE = /^\s*[0-9０-９]{1,3}\s*(?:[.．](?![0-9０-９])|[、)])\s*/

function boundaryAtomTolerance(lineCount: number, hasOptionalPrefix: boolean): number {
  return Math.max(0, lineCount - 1) + (hasOptionalPrefix ? 5 : 0)
}

/** 仅依据字段、分段与预计算行键长过滤后的线性等价键对比确认重复题干，不以原因文案猜测，题号剥离排除小数与全角数字。 */
export function detectDuplicateStem(field: string, before: string, after: string): DuplicateStemMatch | null {
  if (field !== 'stem_text') return null
  if (after.replace(/\s+/g, '').length < 6) return null

  const separators = Array.from(before.matchAll(/\r?\n+/g))
  if (!separators.length) return null

  const ranges: { start: number; end: number; keyCount: number }[] = []
  let cursor = 0
  for (const match of separators) {
    const end = match.index ?? cursor
    ranges.push({ start: cursor, end, keyCount: atomKeys(before.slice(cursor, end)).length })
    cursor = end + match[0].length
  }
  ranges.push({ start: cursor, end: before.length, keyCount: atomKeys(before.slice(cursor)).length })

  const prefixKeys = new Array<number>(ranges.length + 1).fill(0)
  for (let i = 0; i < ranges.length; i++) prefixKeys[i + 1] = prefixKeys[i] + ranges[i].keyCount
  const totalKeys = prefixKeys[ranges.length]

  const afterKeys = atomKeys(after)
  const target = afterKeys.length
  const checkedEmptySpan = new Set<number>()

  for (let split = 1; split < ranges.length; split++) {
    const leftCount = prefixKeys[split]
    const rightCount = totalKeys - leftCount
    if (!leftCount || !rightCount) continue

    const leftSlack = boundaryAtomTolerance(split, true)
    const rightSlack = boundaryAtomTolerance(ranges.length - split, true)
    if (leftCount < target - leftSlack || leftCount > target + leftSlack) continue
    if (rightCount < target - rightSlack || rightCount > target + rightSlack) continue

    if (ranges[split - 1].keyCount === 0 && checkedEmptySpan.has(leftCount)) continue
    checkedEmptySpan.add(leftCount)

    const first = before.slice(0, ranges[split - 1].end)
    const second = before.slice(ranges[split].start)
    if (!first.trim() || !second.trim()) continue

    const exactLeft = Math.abs(leftCount - target) <= boundaryAtomTolerance(split, false)
    const exactRight = Math.abs(rightCount - target) <= boundaryAtomTolerance(ranges.length - split, false)

    if (
      exactLeft
      && keysEqual(atomKeys(first), afterKeys)
      && (keysEqual(atomKeys(second), afterKeys) || keysEqual(atomKeys(second.replace(QUESTION_PREFIX_RE, '')), afterKeys))
    ) {
      return { kept: after, deleted: second }
    }
    if (
      exactRight
      && keysEqual(atomKeys(second), afterKeys)
      && (keysEqual(atomKeys(first), afterKeys) || keysEqual(atomKeys(first.replace(QUESTION_PREFIX_RE, '')), afterKeys))
    ) {
      return { kept: after, deleted: first }
    }
  }
  return null
}

export type FlatMathDiffPart = { kind: 'same' | 'removed' | 'added'; value: string }

const FLAT_MATH_OPERATORS = new Set([
  '+', '-', '\u2212', '=', '<', '>', '*', '/', '!',
  '\\pm', '\\mp', '\\times', '\\div', '\\cdot', '\\ast', '\\star',
  '\\leq', '\\le', '\\geq', '\\ge', '\\neq', '\\ne',
  '\\approx', '\\equiv', '\\sim', '\\simeq', '\\cong', '\\propto',
  '\\parallel', '\\perp', '\\in', '\\notin',
  '\\subset', '\\subseteq', '\\supset', '\\supseteq',
  '\\cup', '\\cap', '\\setminus', '\\land', '\\lor', '\\neg',
  '\\to', '\\rightarrow', '\\leftarrow', '\\Rightarrow', '\\Leftarrow', '\\Leftrightarrow', '\\iff',
  '\\therefore', '\\because',
])

const FLAT_MATH_SYMBOLS = new Set([
  '(', ')', '[', ']', '|', ',', ';', ':',
  '\\alpha', '\\beta', '\\gamma', '\\delta', '\\epsilon', '\\varepsilon', '\\zeta', '\\eta',
  '\\theta', '\\vartheta', '\\iota', '\\kappa', '\\lambda', '\\mu', '\\nu', '\\xi',
  '\\pi', '\\rho', '\\sigma', '\\tau', '\\upsilon', '\\phi', '\\varphi', '\\chi', '\\psi', '\\omega',
  '\\Gamma', '\\Delta', '\\Theta', '\\Lambda', '\\Xi', '\\Pi', '\\Sigma', '\\Phi', '\\Psi', '\\Omega',
  '\\sin', '\\cos', '\\tan', '\\cot', '\\sec', '\\csc', '\\arcsin', '\\arccos', '\\arctan',
  '\\ln', '\\lg', '\\log', '\\exp', '\\max', '\\min', '\\infty', '\\angle', '\\triangle', '\\circ',
])

const FLAT_OPERATOR_ALIASES: Record<string, string> = {
  '\u2212': '-',
  '\\le': '\\leq',
  '\\ge': '\\geq',
  '\\ne': '\\neq',
  '\\to': '\\rightarrow',
}

type FlatMathAtom = {
  kind: 'number' | 'operator' | 'atom'
  key: string
  tokens: MathToken[]
}

function flatMathAtoms(source: string): FlatMathAtom[] | null {
  const tokens = mathTokens(source)
  if (!tokens?.length) return null
  const original = mathml(source)
  if (!original || original !== mathml(tokenSource(tokens))) return null

  const spaced: MathToken[] = []
  for (let index = 0; index < tokens.length;) {
    const end = spacingEnd(tokens, index)
    if (end > index) index = end
    else spaced.push(tokens[index++])
  }
  let normalized = tokens
  if (spaced.length !== tokens.length) {
    const candidate = mathml(tokenSource(spaced))
    if (candidate && withoutMathmlSpacing(original) === withoutMathmlSpacing(candidate)) normalized = spaced
  }

  const atoms: FlatMathAtom[] = []
  for (let i = 0; i < normalized.length;) {
    const tok = normalized[i]
    if (tok.kind === 'opaque') return null
    // 含上下标或分组结构的公式一律走上下完整对照，不做局部拆切。
    if (tok.value === '^' || tok.value === '_' || tok.value === '{' || tok.value === '}') return null

    if (tok.kind === 'symbol' && /^\d$/.test(tok.value)) {
      const group: MathToken[] = [tok]
      i++
      while (i < normalized.length && normalized[i].kind === 'symbol' && /^\d$/.test(normalized[i].value)) {
        group.push(normalized[i++])
      }
      if (
        normalized[i]?.kind === 'symbol' && normalized[i].value === '.'
        && normalized[i + 1]?.kind === 'symbol' && /^\d$/.test(normalized[i + 1].value)
      ) {
        group.push(normalized[i++])
        while (i < normalized.length && normalized[i].kind === 'symbol' && /^\d$/.test(normalized[i].value)) {
          group.push(normalized[i++])
        }
      }
      const literal = group.map((item) => item.value).join('')
      atoms.push({ kind: 'number', key: `num:${literal}`, tokens: group })
      continue
    }

    if (FLAT_MATH_OPERATORS.has(tok.value)) {
      const canonical = FLAT_OPERATOR_ALIASES[tok.value] ?? tok.value
      atoms.push({ kind: 'operator', key: `op:${canonical}`, tokens: [tok] })
      i++
      continue
    }

    if ((tok.kind === 'symbol' && /^[A-Za-z]$/.test(tok.value)) || FLAT_MATH_SYMBOLS.has(tok.value)) {
      atoms.push({ kind: 'atom', key: `sym:${tok.value}`, tokens: [tok] })
      i++
      continue
    }

    // 未列入平坦集合的结构命令（如 \frac、\sqrt、\begin、\left 等）一律回退完整对照。
    return null
  }
  return atoms.length ? atoms : null
}

/** 仅对无结构/上下标的平坦公式做数字、运算符精确差异；任一分片不可独立渲染即回退 null。 */
export function flatMathDiffParts(beforeSource: string, afterSource: string): FlatMathDiffPart[] | null {
  const left = flatMathAtoms(beforeSource)
  const right = flatMathAtoms(afterSource)
  if (!left || !right) return null

  const leftUnits: CorrectionComparisonUnit[] = left.map((atom) => ({
    key: atom.key,
    value: tokenSource(atom.tokens).trimEnd(),
    leading: '',
  }))
  const rightUnits: CorrectionComparisonUnit[] = right.map((atom) => ({
    key: atom.key,
    value: tokenSource(atom.tokens).trimEnd(),
    leading: '',
  }))
  const raw = middleDiff(leftUnits, rightUnits)
  if (!raw) return null

  const rawJoined: { kind: FlatMathDiffPart['kind']; tokens: MathToken[] }[] = []
  let leftIndex = 0
  let rightIndex = 0
  let sameCount = 0
  let removedCount = 0
  let addedCount = 0

  for (const part of raw) {
    if (!part.value && !part.next) continue
    let tokens: MathToken[]
    if (part.kind === 'same') {
      tokens = right[rightIndex]?.tokens ?? left[leftIndex]?.tokens ?? []
      leftIndex++
      rightIndex++
      sameCount++
    } else if (part.kind === 'removed') {
      tokens = left[leftIndex]?.tokens ?? []
      leftIndex++
      removedCount++
    } else {
      tokens = right[rightIndex]?.tokens ?? []
      rightIndex++
      addedCount++
    }
    const last = rawJoined[rawJoined.length - 1]
    if (last?.kind === part.kind) last.tokens.push(...tokens)
    else rawJoined.push({ kind: part.kind, tokens: [...tokens] })
  }

  const maxLen = Math.max(left.length, right.length)
  const changedCount = Math.max(removedCount, addedCount)
  if (!sameCount || !changedCount || (maxLen > 0 && changedCount / maxLen >= 0.65)) return null

  const parts: FlatMathDiffPart[] = rawJoined.map((group) => ({
    kind: group.kind,
    value: tokenSource(group.tokens).trim(),
  })).filter((group) => Boolean(group.value))

  if (!parts.length || !parts.every((part) => mathml(part.value) !== null)) return null
  return parts
}

/** 判断是否为大段替换：无法可靠逐处对齐，或高比例/大块替换时改用上下完整对照。 */
export function isLargeReplacement(parts: CorrectionDiffPart[] | null, before: string, after: string): boolean {
  if (!parts) return true
  const nonWsLen = (value: string) => value.replace(/\s+/g, '').length
  const totalLen = Math.max(nonWsLen(before), nonWsLen(after))
  if (totalLen === 0) return false

  let changedRemoved = 0
  let changedAdded = 0
  let hunkRemoved = 0
  let hunkAdded = 0
  let maxBlock = 0

  const flush = () => {
    const block = Math.min(hunkRemoved, hunkAdded)
    if (block > maxBlock) maxBlock = block
    hunkRemoved = 0
    hunkAdded = 0
  }

  for (const part of parts) {
    if (part.kind === 'same') {
      flush()
    } else if (part.kind === 'removed') {
      const len = nonWsLen(part.value)
      changedRemoved += len
      hunkRemoved += len
    } else {
      const len = nonWsLen(part.value)
      changedAdded += len
      hunkAdded += len
    }
  }
  flush()

  if (maxBlock >= 120) return true
  const changed = Math.max(changedRemoved, changedAdded)
  return totalLen >= 40 && changed / totalLen >= 0.65
}
