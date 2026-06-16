'use client'

import React, { useMemo } from 'react'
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
          if (!isSafeMinerUImagePath(part.content) || !fileId) {
            return (
              <span key={i} className="text-xs text-slate-400" title={part.content}>
                [图片不可用]
              </span>
            )
          }
          const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL || 'http://localhost:8000'
          const src = `${apiBase}/api/v1/storage/${fileId}/mineru_output/${part.content}`
          return (
            <span key={i} className="block my-2 text-center">
              <img src={src} alt={part.alt || ''} className="max-w-full rounded-md border shadow-sm mx-auto" />
            </span>
          )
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
  // Wrap common raw LaTeX commands that MinerU might miss $ for.
  // Negative lookbehind (?<!\$) and lookahead (?!\$) avoid double wrapping.
  let processed = text.replace(/(?<!\$)\\overrightarrow{[^}]+}(?!\$)/g, (m) => `$${m}$`)
  processed = processed.replace(/(?<!\$)\\triangle\s*[A-Z0-9]+(?!\$)/g, (m) => `$${m}$`)
  processed = processed.replace(/(?<!\$)\\angle\s*[A-Z0-9]+(?!\$)/g, (m) => `$${m}$`)
  return processed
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

function isSafeMinerUImagePath(path: string): boolean {
  const normalized = path.trim().replaceAll('\\', '/')
  let decoded = normalized
  try {
    decoded = decodeURIComponent(normalized)
  } catch {
    return false
  }

  return (
    decoded.startsWith('images/') &&
    !decoded.includes('..') &&
    !decoded.startsWith('/') &&
    !/^[a-z][a-z0-9+.-]*:/i.test(decoded)
  )
}

function InlineLatex({ latex }: { latex: string }) {
  let html: string | null = null

  try {
    html = katex.renderToString(latex, {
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
      ${latex}$
    </span>
  )
}

function BlockLatex({ latex }: { latex: string }) {
  let html: string | null = null

  try {
    html = katex.renderToString(latex, {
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
      $${latex}$$
    </span>
  )
}
