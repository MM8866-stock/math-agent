// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/model-preview.ts）。
/**
 * 模块职责：模型输出预览的安全渲染，负责 Markdown/MathML 净化与资源上限控制。
 */

import createDOMPurify from 'dompurify'
import katex from 'katex'
import { Marked, type Token, type Tokens } from 'marked'

/** 预览渲染的资源上限；调用方只能调小，不会超过内部硬上限。 */
export interface PreviewLimits {
  maxNodes?: number
  maxDepth?: number
  maxFormulaLength?: number
}

const HARD_LIMITS = { maxNodes: 5000, maxDepth: 32, maxFormulaLength: 2000 }
const TAGS = [
  'p', 'br', 'hr', 'strong', 'em', 'del', 'blockquote', 'ul', 'ol', 'li',
  'pre', 'code', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'a',
  'table', 'thead', 'tbody', 'tr', 'th', 'td', 'span',
  'math', 'semantics', 'annotation', 'mrow', 'mi', 'mn', 'mo', 'mtext',
  'mfrac', 'msqrt', 'mroot', 'msup', 'msub', 'msubsup', 'munder', 'mover',
  'munderover', 'mtable', 'mtr', 'mtd', 'mspace', 'mstyle', 'mpadded',
  'mphantom', 'menclose', 'mmultiscripts', 'mprescripts', 'none',
]
// Native MathML needs no inline CSS or SVG. Attributes are further constrained
// by the sanitizer hook; raw Markdown HTML never enters this allowlist.
const ATTRIBUTES = [
  'href', 'rel', 'target', 'display', 'encoding', 'mathvariant', 'displaystyle',
  'scriptlevel', 'stretchy', 'fence', 'separator', 'accent', 'accentunder',
  'columnalign', 'rowalign', 'columnspacing', 'rowspacing', 'linethickness',
  'width', 'height', 'depth', 'lspace', 'rspace', 'voffset', 'minsize', 'maxsize',
]

function escapeText(value: string) {
  return value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;')
}

function safeLink(value: string) {
  if (!/^https:\/\//i.test(value) || /[\s\u0000-\u001f\u007f]/.test(value)) return null
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : null
  } catch { return null }
}

// 把调用方给的上限夹在硬上限内，非法值一律回落到硬上限。
function limitsFor(requested: PreviewLimits) {
  return Object.fromEntries(Object.entries(HARD_LIMITS).map(([key, hard]) => {
    const value = requested[key as keyof PreviewLimits]
    return [key, value === undefined ? hard : Number.isFinite(value) ? Math.max(1, Math.min(hard, Math.floor(value))) : hard]
  })) as typeof HARD_LIMITS
}

/** A fresh parser, macro dictionary and sanitizer for every untrusted result. */
// 每次渲染都新建解析器、宏表与净化器，避免不可信内容之间的状态残留。
export function renderModelPreview(content: string, requested: PreviewLimits = {}) {
  const fallback = () => ({ html: escapeText(content), fallback: true })
  if (typeof window === 'undefined' || content.length > 65_536) return fallback()
  const limits = limitsFor(requested)
  try {
    const parser = new Marked({
      gfm: true,
      renderer: {
        html: ({ text }) => escapeText(text),
        image: ({ text }) => escapeText(text),
        link({ href, tokens }) {
          const label = this.parser.parseInline(tokens)
          const safe = safeLink(href)
          return safe ? `<a href="${escapeText(safe)}" rel="noopener noreferrer" target="_blank">${label}</a>` : label
        },
      },
      extensions: [{
        name: 'boundedMath',
        level: 'inline',
        start: (source) => source.search(/\$|\\\(|\\\[/),
        tokenizer(source) {
          const match = /^(\$\$|\\\[)([\s\S]*?)(?:\$\$|\\\])/.exec(source)
            || /^(\$|\\\()([^\n]*?)(?:\$(?!\$)|\\\))/.exec(source)
          if (!match || !match[2]) return undefined
          if (match[2].length > limits.maxFormulaLength) throw new Error('formula limit')
          return { type: 'boundedMath', raw: match[0], text: match[2], displayMode: match[1] === '$$' || match[1] === '\\[' }
        },
        renderer(token: Token) {
          const math = token as Tokens.Generic
          return katex.renderToString(math.text, {
            output: 'mathml', displayMode: math.displayMode, trust: false,
            maxExpand: 100, maxSize: 10, throwOnError: true, strict: 'error', macros: {},
          })
        },
      }],
    })
    const tokens = parser.lexer(content)
    // Stop nested parser input before recursive rendering. The final DOM check
    // below also counts nodes introduced by KaTeX and the HTML parser.
    const pending: { value: unknown; depth: number }[] = [{ value: tokens, depth: 0 }]
    let tokenCount = 0
    while (true) {
      const entry = pending.pop()
      if (!entry) break
      const { value, depth } = entry
      if (depth > limits.maxDepth || ++tokenCount > limits.maxNodes) throw new Error('token limit')
      if (Array.isArray(value)) pending.push(...value.map((item) => ({ value: item, depth })))
      else if (value && typeof value === 'object') {
        for (const child of Object.values(value)) {
          if (child && typeof child === 'object') pending.push({ value: child, depth: depth + 1 })
        }
      }
    }
    const purify = createDOMPurify(window)
    purify.addHook('uponSanitizeAttribute', (node, data) => {
      if (data.attrName === 'href') data.keepAttr = node.nodeName.toLowerCase() === 'a' && safeLink(data.attrValue) !== null
      else if (data.attrName === 'rel') data.attrValue = 'noopener noreferrer'
      else if (data.attrName === 'target') data.attrValue = '_blank'
      else if (['width', 'height', 'depth', 'lspace', 'rspace', 'voffset', 'minsize', 'maxsize', 'linethickness', 'rowspacing', 'columnspacing'].includes(data.attrName)) {
        data.keepAttr = data.attrValue.split(/\s+/).every((size) => /^-?\d+(?:\.\d+)?(?:em|ex|px|pt)?$/.test(size) && Math.abs(parseFloat(size)) <= 10)
      } else if (data.attrName === 'scriptlevel') data.keepAttr = /^[0-2]$/.test(data.attrValue)
    })
    const fragment = purify.sanitize(parser.parser(tokens), {
      ALLOWED_TAGS: TAGS, ALLOWED_ATTR: ATTRIBUTES, ALLOW_DATA_ATTR: false,
      ALLOW_ARIA_ATTR: false, RETURN_DOM_FRAGMENT: true,
    })
    const nodes = [...fragment.childNodes].map((node) => ({ node, depth: 1 }))
    let nodeCount = 0
    while (true) {
      const entry = nodes.pop()
      if (!entry) break
      const { node, depth } = entry
      if (++nodeCount > limits.maxNodes || depth > limits.maxDepth) throw new Error('DOM limit')
      nodes.push(...[...node.childNodes].map((child) => ({ node: child, depth: depth + 1 })))
    }
    // Only serialize the sanitized fragment. No plugin or HTML mutation follows.
    const container = document.createElement('div')
    container.append(fragment)
    return { html: container.innerHTML, fallback: false }
  } catch {
    return fallback()
  }
}
