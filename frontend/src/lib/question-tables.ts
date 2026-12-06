/**
 * 模块职责：题目富文本中的表格解析与净化，把 HTML/Markdown 表格转成结构化数据。
 */
import createDOMPurify from 'dompurify'
import { Marked, type Tokens } from 'marked'

/** 表格单元格：文本、是否表头与合并跨度。 */
export interface QuestionTableCell {
  text: string
  header: boolean
  colSpan: number
  rowSpan: number
}

/** 解析结果块：普通文本，或一张带可选标题的表格。 */
export type QuestionContentBlock =
  | { kind: 'text'; text: string }
  | { kind: 'table'; rows: QuestionTableCell[][]; caption?: string }

const TABLE_PATTERN = /<table\b[^>]*>[\s\S]*?<\/table\s*>/gi
// 解析上限：节点或单元格过多时放弃表格解析，避免异常文档拖垮渲染。
const MAX_NODES = 5000

/** 快速判断文本是否可能含表格（HTML table 或 Markdown 竖线），用于跳过昂贵的解析。 */
export function mayContainQuestionTable(text: string): boolean {
  return /<table\b|\|/i.test(text)
}

function span(value: string | null): number {
  return value && /^\d{1,3}$/.test(value) && Number(value) >= 1 && Number(value) <= 100 ? Number(value) : 1
}

function cellText(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? ''
  if (node.nodeName === 'BR') return '\n'
  return Array.from(node.childNodes, cellText).join('')
}

/** Browser-only parsing; only plain cell data leaves the sanitizer. */
export function parseQuestionTables(text: string): QuestionContentBlock[] | null {
  if (typeof window === 'undefined' || text.length > 65_536) return null
  try {
    const purify = createDOMPurify(window)
    const blocks: QuestionContentBlock[] = []
    const addText = (value: string) => {
      if (!value) return
      const last = blocks.at(-1)
      if (last?.kind === 'text') last.text += value
      else blocks.push({ kind: 'text', text: value })
    }
    const htmlTable = (source: string): QuestionContentBlock | null => {
      const fragment = purify.sanitize(source, {
        ALLOWED_TAGS: ['table', 'thead', 'tbody', 'tfoot', 'caption', 'tr', 'td', 'th', 'br'],
        ALLOWED_ATTR: ['colspan', 'rowspan'], ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false,
        RETURN_DOM_FRAGMENT: true,
      })
      const pending = Array.from(fragment.childNodes, node => ({ node, depth: 1 }))
      let count = 0
      while (true) {
        const entry = pending.pop()
        if (!entry) break
        const { node, depth } = entry
        if (++count > MAX_NODES || depth > 32) throw new Error('table limit')
        pending.push(...Array.from(node.childNodes, child => ({ node: child, depth: depth + 1 })))
      }
      const table = fragment.querySelector('table')
      if (!table || table.querySelector('table')) return null
      const rows = Array.from(table.querySelectorAll('tr'), row =>
        Array.from(row.children).filter(cell => ['TD', 'TH'].includes(cell.tagName)).map(cell => ({
          text: cellText(cell), header: cell.tagName === 'TH',
          colSpan: span(cell.getAttribute('colspan')), rowSpan: span(cell.getAttribute('rowspan')),
        })),
      )
      return rows.length && rows.every(row => row.length) ? {
        kind: 'table', rows, caption: table.querySelector('caption')?.textContent ?? undefined,
      } : null
    }
    const tokens = new Marked({ gfm: true }).lexer(text)
    let cells = 0
    for (const token of tokens) {
      if (token.type === 'table') {
        const tableToken = token as Tokens.Table
        const rows = [tableToken.header, ...tableToken.rows].map((row, index) => row.map(cell => ({
          text: cell.text, header: index === 0, colSpan: 1, rowSpan: 1,
        })))
        cells += rows.reduce((total, row) => total + row.length, 0)
        blocks.push({ kind: 'table', rows })
      } else if (token.type !== 'code') {
        let cursor = 0
        for (const match of token.raw.matchAll(TABLE_PATTERN)) {
          const start = match.index
          addText(token.raw.slice(cursor, start))
          const table = htmlTable(match[0])
          if (table?.kind === 'table') {
            cells += table.rows.reduce((total, row) => total + row.length, 0)
            blocks.push(table)
          } else addText(match[0])
          cursor = start + match[0].length
        }
        addText(token.raw.slice(cursor))
      } else addText(token.raw)
      if (cells > MAX_NODES) throw new Error('cell limit')
    }
    return blocks.some(block => block.kind === 'table') ? blocks : null
  } catch {
    return null
  }
}
