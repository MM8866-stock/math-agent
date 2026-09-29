// 模块职责：前端业务功能模块（frontend/src/features/settings/SafeModelPreview.tsx）。

'use client'

import { useMemo } from 'react'
import { renderModelPreview, type PreviewLimits } from '@/lib/model-preview'

export function SafeModelPreview({ content, limits }: { content: string; limits?: PreviewLimits }) {
  const preview = useMemo(() => renderModelPreview(content, limits), [content, limits])
  return <div className="min-w-0 space-y-2 overflow-x-auto break-words">
    {preview.fallback ? <><p className="text-xs text-amber-800">预览超限或公式不可解析，已显示纯文本。</p><pre className="whitespace-pre-wrap">{content}</pre></> : <div dangerouslySetInnerHTML={{ __html: preview.html }} />}
  </div>
}
