import React from 'react'

import LatexRenderer from '@/components/LatexRenderer'

/**
 * 渲染带关键词高亮的题干文本。
 *
 * 参数:
 * text: 原始题干文本。
 * keyword: 搜索关键词。
 * fileId: 题目来源文件编号，用于渲染 MinerU 图片。
 *
 * 返回:
 * 保留公式结构并高亮普通文本命中的 React 节点。
 */
export function renderHighlightedText(
  text: string,
  keyword: string,
  fileId?: string | null,
): React.ReactNode {
  const trimmedKeyword = keyword.trim()
  if (!trimmedKeyword) return <LatexRenderer text={text} fileId={fileId ?? undefined} />

  const parts: React.ReactNode[] = []
  const latexPattern = /\$\$[\s\S]*?\$\$|\$[^$\n]+?\$/g
  let lastIndex = 0
  let match: RegExpExecArray | null

  while ((match = latexPattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(
        renderHighlightedPlainText(
          text.slice(lastIndex, match.index),
          trimmedKeyword,
          `text-${lastIndex}`,
        ),
      )
    }
    parts.push(
      <LatexRenderer key={`latex-${match.index}`} text={match[0]} fileId={fileId ?? undefined} />,
    )
    lastIndex = match.index + match[0].length
  }

  if (lastIndex < text.length) {
    parts.push(
      renderHighlightedPlainText(
        text.slice(lastIndex),
        trimmedKeyword,
        `text-${lastIndex}`,
      ),
    )
  }

  return parts.length > 0 ? parts : <LatexRenderer text={text} fileId={fileId ?? undefined} />
}

/**
 * 高亮普通文本中的搜索关键词。
 *
 * 参数:
 * text: 不包含公式的普通文本片段。
 * trimmedKeyword: 已去首尾空白的关键词。
 * keyPrefix: React key 前缀。
 *
 * 返回:
 * 普通文本和 mark 节点数组。
 */
function renderHighlightedPlainText(
  text: string,
  trimmedKeyword: string,
  keyPrefix: string,
) {
  const escapedKeyword = trimmedKeyword.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const keywordPattern = new RegExp(`(${escapedKeyword})`, 'gi')
  const parts = text.split(keywordPattern)

  return parts.map((part, index) => {
    if (part.toLocaleLowerCase() !== trimmedKeyword.toLocaleLowerCase()) {
      return <React.Fragment key={`${keyPrefix}-${index}`}>{part}</React.Fragment>
    }

    return (
      <mark key={`${keyPrefix}-${index}`} className="rounded bg-yellow-200 px-1">
        {part}
      </mark>
    )
  })
}

