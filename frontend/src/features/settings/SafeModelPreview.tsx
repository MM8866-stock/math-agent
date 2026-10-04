// 模块职责：前端业务功能模块（frontend/src/features/settings/SafeModelPreview.tsx）。
/**
 * 模块职责：模型输出的安全预览组件，超限或公式不可解析时回落到纯文本。
 */

'use client'

import { useMemo } from 'react'
import { renderModelPreview, type PreviewLimits } from '@/lib/model-preview'

/** 渲染净化后的模型输出 HTML；降级时给出提示并显示原文。 */
export function SafeModelPreview({ content, limits }: { content: string; limits?: PreviewLimits }) {
  const preview = useMemo(() => renderModelPreview(content, limits), [content, limits])
  return <div className="min-w-0 space-y-2 overflow-x-auto break-words">
    {preview.fallback ? <><p className="text-xs text-amber-800">预览超限或公式不可解析，已显示纯文本。</p><pre className="whitespace-pre-wrap">{content}</pre></> : <div dangerouslySetInnerHTML={{ __html: preview.html }} />}
  </div>
}
