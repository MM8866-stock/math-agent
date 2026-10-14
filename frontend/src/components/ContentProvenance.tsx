import type { ContentProvenanceEntryDto } from '@/lib/api'

interface ContentProvenanceProps {
  provenance?: ContentProvenanceEntryDto | null
  /** 当前字段不同于已存文本时，不能沿用已存来源。 */
  modified?: boolean
}

const SOURCE_LABELS = {
  original: { label: '原文识别', className: 'bg-slate-100 text-slate-700' },
  ai_generated: { label: 'AI 自动生成', className: 'bg-indigo-50 text-indigo-700' },
  human: { label: '人工编辑', className: 'bg-emerald-50 text-emerald-700' },
}

/** 只显示后端字段来源；无记录或未知来源不推断为原文。 */
export function ContentProvenance({ provenance, modified = false }: ContentProvenanceProps) {
  if (modified) {
    return <span className="inline-flex rounded-full bg-amber-50 px-2 py-0.5 text-xs font-normal text-amber-800" title="当前字段有未保存修改，保存后以后端返回的来源为准。">未保存修改</span>
  }
  if (!provenance || typeof provenance !== 'object') return null
  const source = provenance.source
  if (source !== 'original' && source !== 'ai_generated' && source !== 'human') return null
  if (typeof provenance.content_hash !== 'string' || !provenance.content_hash) return null

  const view = SOURCE_LABELS[source]
  const details = source === 'ai_generated' ? [
    typeof provenance.model_name === 'string' && provenance.model_name.trim() ? `模型：${provenance.model_name}` : null,
    typeof provenance.generated_at === 'string' && provenance.generated_at.trim() ? `生成时间：${provenance.generated_at}` : null,
  ].filter(Boolean).join('；') : ''

  return <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-normal ${view.className}`} title={details || undefined}>{view.label}</span>
}
