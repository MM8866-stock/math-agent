'use client'

import { useEffect, useRef, useState } from 'react'
import { getSplitEvidence, type PaginatedResponse, type SplitEvidenceItemDto } from '@/lib/api'
import { SafeModelPreview } from '@/features/settings/SafeModelPreview'
import { Pagination } from '@/components/Pagination'

const reasons = { header: '页眉 / 标题', footer: '页脚', instruction: '作答说明', unclassified: '未分类原文' }

export function SplitSourceEvidence({ candidateId, excludedCount, unmatchedCount }: {
  candidateId: string; excludedCount: number; unmatchedCount: number
}) {
  const [kind, setKind] = useState<'excluded' | 'unmatched'>('excluded')
  const [result, setResult] = useState<PaginatedResponse<SplitEvidenceItemDto> | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(false)
  const request = useRef(0)
  useEffect(() => () => { request.current += 1 }, [])

  const load = async (nextKind: 'excluded' | 'unmatched', page = 1) => {
    const current = ++request.current
    setLoading(true)
    setError(false)
    setKind(nextKind)
    setResult(null)
    try {
      const value = await getSplitEvidence(candidateId, nextKind, page)
      if (current === request.current) setResult(value)
    } catch { if (current === request.current) setError(true) }
    finally { if (current === request.current) setLoading(false) }
  }

  return <section aria-label="全卷来源证据" className="mt-4 space-y-3 border-t border-slate-200 pt-3">
    <div className="flex flex-wrap gap-3 text-xs">
      <button type="button" disabled={loading || !excludedCount} onClick={() => void load('excluded')} className="underline disabled:opacity-50">查看被忽略的原文（{excludedCount}）</button>
      <button type="button" disabled={loading || !unmatchedCount} onClick={() => void load('unmatched')} className="underline disabled:opacity-50">查看未关联答案（{unmatchedCount}）</button>
    </div>
    {loading ? <p className="text-xs text-slate-500">正在验证来源…</p> : null}
    {error ? <p role="alert" className="text-xs text-red-700">来源证据暂不可用，请重新选择证据类型重试。编辑内容已保留。</p> : null}
    {result ? <div className="space-y-3">
      {result.items.map((item) => <div key={`${kind}-${item.start}-${item.end}`} className="rounded-lg border border-amber-200 bg-amber-50 p-3">
        <p className="mb-2 text-xs text-amber-900">{item.reason ? reasons[item.reason] : `未关联答案 · 题号 ${item.question_no || '未知'}`} · 原文区间 [{item.start}, {item.end})</p>
        <SafeModelPreview content={item.text} limits={{ maxNodes: Math.max(1, Math.floor(2500 / Math.max(1, result.items.length))) }} />
      </div>)}
      {!result.items.length ? <p className="text-xs text-slate-500">没有此类来源区间。</p> : null}
      <Pagination page={result.page} pageSize={result.page_size} total={result.total} disabled={loading} onPageChange={(page) => void load(kind, page)} />
    </div> : null}
  </section>
}
