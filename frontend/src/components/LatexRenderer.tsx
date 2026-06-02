'use client'

import React, { useMemo } from 'react'
import katex from 'katex'

interface LatexRendererProps {
  text: string
  className?: string
}

/**
 * Renders text with inline ($...$) and block ($$...$$) LaTeX via KaTeX.
 * - throwOnError=false: invalid LaTeX shows red background + source
 * - No dangerouslySetInnerHTML with untrusted content
 */
export default function LatexRenderer({ text, className = '' }: LatexRendererProps) {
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
        return null
      })}
    </span>
  )
}

interface Part {
  type: 'text' | 'inline' | 'block'
  content: string
}

function parseLatexText(text: string): Part[] {
  const parts: Part[] = []
  // Match $$...$$ (block) and $...$ (inline)
  const regex = /\$\$([\s\S]*?)\$\$|\$([^$\n]+?)\$/g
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
    }

    lastIndex = match.index + match[0].length
  }

  // Remaining text
  if (lastIndex < text.length) {
    parts.push({ type: 'text', content: text.slice(lastIndex) })
  }

  return parts
}

function InlineLatex({ latex }: { latex: string }) {
  let html: string | null = null

  try {
    html = katex.renderToString(latex, {
      throwOnError: false,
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
      output: 'html',
    })
  } catch {
    html = null
  }

  if (html !== null) {
    return (
      <div
        className="block-latex my-2 text-center"
        dangerouslySetInnerHTML={{ __html: html }}
      />
    )
  }

  return (
    <div
      className="block bg-red-100 text-red-800 p-2 rounded font-mono text-xs my-2"
      title="LaTeX render error"
    >
      $${latex}$$
    </div>
  )
}
