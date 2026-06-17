'use client'

import React, { useMemo, useState } from 'react'
import katex from 'katex'

interface LatexRendererProps {
  text: string
  className?: string
  fileId?: string | null
}

/**
 * Renders text with inline ($...$) and block ($$...$$) LaTeX via KaTeX.
 * - throwOnError=false: invalid LaTeX shows red background + source
 * - No dangerouslySetInnerHTML with untrusted content
 */
export default function LatexRenderer({ text, className = '', fileId }: LatexRendererProps) {
  const parts = useMemo(() => parseLatexText(text || ''), [text])

  if (!text) return null

  return (
    <span className={className}>
      {parts.map((part, i) => {
        if (part.type === 'text') {
          return <span key={i}>{part.content}</span>
        }
        if (part.type === 'inline') {
          return <InlineLatex key={i} latex={part.content} />
        }
        if (part.type === 'block') {
          return <BlockLatex key={i} latex={part.content} />
        }
        if (part.type === 'image') {
          // Image paths come from OCR/LLM-produced markdown (untrusted).
          // Only MinerU-relative `images/...` paths are allowed; anything
          // else (external URLs etc.) is never used as an img src.
          const imagePath = normalizeMinerUImagePath(part.content)
          if (!imagePath || !fileId) {
            return (
              <span key={i} className="text-xs text-slate-400" title={part.content}>
                [图片不可用]
              </span>
            )
          }
          const src = `${getApiOrigin()}/api/v1/storage/${fileId}/mineru_output/${imagePath}`
          return <InlineImage key={i} src={src} alt={part.alt || ''} sourcePath={part.content} />
        }
        return null
      })}
    </span>
  )
}

interface Part {
  type: 'text' | 'inline' | 'block' | 'image'
  content: string
  alt?: string
}

function preprocessRawLatex(text: string): string {
  if (!text) return text
  const normalized = text
    .replace(/\\\(([\s\S]*?)\\\)/g, (_match, latex) => `$${latex}$`)
    .replace(/\\\[([\s\S]*?)\\\]/g, (_match, latex) => `$$${latex}$$`)

  const protectedPattern = /\$\$([\s\S]*?)\$\$|\$([^$\n]+?)\$|!\[([^\]]*)\]\(([^)]+)\)/g
  let lastIndex = 0
  let processed = ''
  let match: RegExpExecArray | null

  while ((match = protectedPattern.exec(normalized)) !== null) {
    processed += wrapBareLatex(normalized.slice(lastIndex, match.index))
    processed += match[0]
    lastIndex = match.index + match[0].length
  }

  processed += wrapBareLatex(normalized.slice(lastIndex))
  return processed
}

function wrapBareLatex(text: string): string {
  const commandPattern =
    /((?:\\(?:left|right|frac|sqrt|leqslant|geqslant|leq|geq|subseteq|subsetneqq|subset|supseteq|cup|cap|complement|mathbf|mathbb|varnothing|emptyset|mid|quad|cdots|ldots|overrightarrow|vec|in|notin|times|angle|triangle|because|therefore|[{}])|[A-Za-z]\s*[=<>≤≥])[^，。；;\n]*)/g

  return text.replace(commandPattern, (match) => {
    const trimmed = match.trim()
    if (!trimmed || trimmed.startsWith('$') || trimmed.endsWith('$')) return match
    const leading = match.match(/^\s*/)?.[0] || ''
    const trailing = match.match(/\s*$/)?.[0] || ''
    return `${leading}$${trimmed}$${trailing}`
  })
}

function parseLatexText(text: string): Part[] {
  const parts: Part[] = []
  text = preprocessRawLatex(text)
  // Match $$...$$ (block), $...$ (inline), or ![](...) (image)
  const regex = /\$\$([\s\S]*?)\$\$|\$([^$\n]+?)\$|!\[([^\]]*)\]\(([^)]+)\)/g
  let lastIndex = 0
  let match

  while ((match = regex.exec(text)) !== null) {
    // Text before the match
    if (match.index > lastIndex) {
      parts.push({ type: 'text', content: text.slice(lastIndex, match.index) })
    }

    if (match[1] !== undefined) {
      // Block formula $$...$$
      parts.push({ type: 'block', content: match[1].trim() })
    } else if (match[2] !== undefined) {
      // Inline formula $...$
      parts.push({ type: 'inline', content: match[2].trim() })
    } else if (match[4] !== undefined) {
      // Markdown image ![](...)
      parts.push({ type: 'image', alt: match[3], content: match[4] })
    }

    lastIndex = match.index + match[0].length
  }

  // Remaining text
  if (lastIndex < text.length) {
    parts.push({ type: 'text', content: text.slice(lastIndex) })
  }

  return parts
}

function normalizeMinerUImagePath(path: string): string | null {
  const normalized = path.trim().replaceAll('\\', '/')
  let decoded = normalized
  try {
    decoded = decodeURIComponent(normalized)
  } catch {
    return null
  }

  decoded = decoded.replace(/^\.\//, '')
  decoded = decoded.replace(/^mineru_output\//, '')
  if (decoded.startsWith('/')) decoded = decoded.slice(1)

  if (
    !decoded.startsWith('images/') ||
    decoded.includes('..') ||
    /^[a-z][a-z0-9+.-]*:/i.test(decoded)
  ) {
    return null
  }
  return decoded
}

function getApiOrigin() {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL || 'http://localhost:8000'
  return configured.replace(/\/api\/v1\/?$/, '').replace(/\/$/, '')
}

function normalizeLatexSource(latex: string) {
  const stripped = latex
    .trim()
    .replace(/\\\(|\\\)|\\\[|\\\]/g, '')
  const textCommandPattern = /\\text\{[^}]*\}/g
  let lastIndex = 0
  let normalized = ''
  let match: RegExpExecArray | null

  while ((match = textCommandPattern.exec(stripped)) !== null) {
    normalized += stripped
      .slice(lastIndex, match.index)
      .replace(/([\u4e00-\u9fff]+)/g, '\\text{$1}')
    normalized += match[0]
    lastIndex = match.index + match[0].length
  }

  normalized += stripped.slice(lastIndex).replace(/([\u4e00-\u9fff]+)/g, '\\text{$1}')
  return normalized
}

function InlineImage({ src, alt, sourcePath }: { src: string; alt: string; sourcePath: string }) {
  const [failed, setFailed] = useState(false)
  if (failed) {
    return (
      <span className="text-xs text-slate-400" title={sourcePath}>
        [图片不可用]
      </span>
    )
  }
  return (
    <span className="block my-2 text-center">
      {/* eslint-disable-next-line @next/next/no-img-element -- MinerU image host/path is dynamic and already validated above. */}
      <img
        src={src}
        alt={alt}
        onError={() => setFailed(true)}
        className="max-w-full rounded-md border shadow-sm mx-auto"
      />
    </span>
  )
}

function InlineLatex({ latex }: { latex: string }) {
  let html: string | null = null
  const normalized = normalizeLatexSource(latex)

  try {
    html = katex.renderToString(normalized, {
      throwOnError: false,
      strict: 'warn',
      trust: false,
      output: 'html',
    })
  } catch {
    html = null
  }

  if (html !== null) {
    return (
      <span
        className="inline-latex"
        dangerouslySetInnerHTML={{ __html: html }}
      />
    )
  }

  return (
    <span
      className="inline-block bg-red-100 text-red-800 px-1 rounded font-mono text-xs"
      title="LaTeX render error"
    >
      ${normalized}$
    </span>
  )
}

function BlockLatex({ latex }: { latex: string }) {
  let html: string | null = null
  const normalized = normalizeLatexSource(latex)

  try {
    html = katex.renderToString(normalized, {
      throwOnError: false,
      displayMode: true,
      strict: 'warn',
      trust: false,
      output: 'html',
    })
  } catch {
    html = null
  }

  // span + display:block — the renderer's root is a <span>, and a <div>
  // inside it is invalid HTML that breaks SSR hydration.
  if (html !== null) {
    return (
      <span
        className="block-latex block my-2 text-center"
        dangerouslySetInnerHTML={{ __html: html }}
      />
    )
  }

  return (
    <span
      className="block bg-red-100 text-red-800 p-2 rounded font-mono text-xs my-2"
      title="LaTeX render error"
    >
      $${normalized}$$
    </span>
  )
}
