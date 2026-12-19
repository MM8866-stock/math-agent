'use client'

import { useEffect, useRef, useState } from 'react'
import type { QuestionDto } from '@/lib/api'
import { api } from '@/lib/api/client'
import { type MetadataCourseScope } from '@/lib/api/question-metadata'
import { supportsQuestionMetadata } from '@/lib/subjects'
import { metadataErrorMessage } from '@/lib/view-models/question-metadata'

interface Outcome { id: string; message: string }
const button = 'rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:opacity-50'

/** 所选题目变化即重建批次，不携带隐藏选择或旧评估。 */
export function MetadataBatchActions({ questions, disabled }: { questions: QuestionDto[]; disabled: boolean }) {
  const supported = questions.filter((q) => supportsQuestionMetadata(q.subject))
  if (questions.length > 0 && supported.length === 0) return null
  return (
    <BatchSession
      key={supported.map((q) => `${q.id}:${q.version}`).join(',')}
      questions={supported}
      excludedCount={questions.length - supported.length}
      disabled={disabled}
    />
  )
}

function BatchSession({ questions, excludedCount, disabled }: { questions: QuestionDto[]; excludedCount: number; disabled: boolean }) {
  const [scope, setScope] = useState<MetadataCourseScope | ''>('')
  const [busy, setBusy] = useState(false)
  const [outcomes, setOutcomes] = useState<Outcome[]>([])
  const [error, setError] = useState<string | null>(null)
  const abort = useRef<AbortController | null>(null)
  const requestKey = useRef<string | null>(null)
  useEffect(() => {
    abort.current = new AbortController()
    return () => abort.current?.abort()
  }, [])
  const blocked = disabled || busy || !questions.length || questions.length > 20
  const signal = () => abort.current?.signal
  const alive = () => !abort.current?.signal.aborted
  const run = async (action: () => Promise<void>) => {
    if (blocked) return
    setBusy(true); setError(null); setOutcomes([])
    try { await action() } catch (cause) { if (alive()) setError(metadataErrorMessage(cause)) }
    finally { if (alive()) setBusy(false) }
  }
  const analyze = () => run(async () => {
    if (!scope) return
    requestKey.current ??= crypto.randomUUID()
    const { data } = await api.post<{ items: Array<{ question_id: string; result: string; message?: string; reason?: string }> }>('/question-metadata/batches', {
      idempotency_key: requestKey.current,
      items: questions.map((q) => ({ question_id: q.id, version: q.version, course_scope: scope })),
    }, { signal: signal() })
    if (!alive()) return
    requestKey.current = null
    setOutcomes(data.items.map((item) => ({ id: item.question_id, message: item.result === 'accepted' ? '已提交分析' : item.result === 'reused' ? '已复用分析任务' : `未提交：${item.message || item.reason || '请求被拒绝'}` })))
  })
  return <section aria-label="批量元数据分析" className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
    <h2 className="font-semibold">批量元数据分析</h2>
    <p className="text-sm text-slate-600">每次最多 20 题。AI 生成的知识点、方法和难度自动入库，保留已有人工决定。分析可能产生费用。</p>
    {excludedCount > 0 ? <p className="text-xs text-slate-500">已自动排除 {excludedCount} 道暂不支持数学知识点与三维难度分析的英语题目。</p> : null}
    {questions.length > 20 ? <p role="alert">最多选择 20 题。</p> : null}
    <div className="flex flex-wrap items-center gap-2">
      <label>批量课程范围 <select className={button} value={scope} disabled={blocked} onChange={(event) => { setScope(event.target.value as MetadataCourseScope | ''); requestKey.current = null }}>
        <option value="">请选择高中范围</option><option value="hs_required">高中数学必修</option><option value="hs_required_plus_selective">高中数学必修与选择性必修</option>
      </select></label>
      <button type="button" className={button} disabled={blocked || !scope} onClick={() => void analyze()}>分析所选题目</button>
    </div>
    {busy ? <p role="status">正在逐题处理…</p> : null}
    {error ? <p role="alert" className="text-red-700">{error}</p> : null}
    {outcomes.length ? <ul aria-label="批量元数据结果" className="space-y-1 text-sm">{outcomes.map((item, index) => <li key={`${item.id}:${index}`}>题目 {questions.find((q) => q.id === item.id)?.question_number ?? item.id}：{item.message}</li>)}</ul> : null}
  </section>
}
