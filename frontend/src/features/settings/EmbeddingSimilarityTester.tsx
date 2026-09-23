'use client'

import { useRef, useState } from 'react'

import {
  runEmbeddingSimilarity,
  type EmbeddingSimilarityDto,
  type ModelBindingDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'


interface EmbeddingSimilarityTesterProps {
  bindings: ModelBindingDto[]
  onRefresh?: () => Promise<void> | void
}

const TESTABLE_STATUSES = new Set(['draft', 'ready', 'active'])

export function EmbeddingSimilarityTester({ bindings }: EmbeddingSimilarityTesterProps) {
  const testableBindings = bindings.filter(
    (binding) => binding.enabled && binding.namespace_state === 'trusted' && TESTABLE_STATUSES.has(binding.status),
  )
  const [selectedBindingId, setSelectedBindingId] = useState('')
  const [textA, setTextA] = useState('')
  const [textB, setTextB] = useState('')
  const [result, setResult] = useState<EmbeddingSimilarityDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const selectedBinding = testableBindings.find((binding) => binding.id === selectedBindingId)
    || testableBindings[0]

  const run = async () => {
    if (busyRef.current) return
    if (!selectedBinding) {
      setError('没有可用于试算的题目向量配置。')
      return
    }
    if (!textA.trim() || !textB.trim()) {
      setError('请分别填写两个样本。')
      return
    }
    busyRef.current = true
    setBusy(true)
    setError(null)
    setResult(null)
    try {
      setResult(await runEmbeddingSimilarity({
        binding_id: selectedBinding.id,
        text_a: textA,
        text_b: textB,
      }))
    } catch (requestError) {
      setError(toErrorView(requestError).message)
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  if (!testableBindings.length) {
    return <p className="rounded-lg bg-slate-50 p-4 text-sm text-slate-700">尚无可用于试算的草稿、就绪或生效题目向量配置。</p>
  }

  return (
    <section aria-label="向量相似度试算" className="space-y-4">
      <p className="text-sm text-slate-600">仅试算，未修改题库。</p>
      <p className="text-sm text-slate-600">文本仅用于本次安全试算，不会写入审核队列或浏览器持久化存储。</p>
      <label className="grid gap-1 text-sm">
        向量配置版本
        <select
          value={selectedBinding?.id || ''}
          disabled={busy}
          onChange={(event) => setSelectedBindingId(event.target.value)}
          className="rounded-lg border border-slate-300 px-3 py-2"
        >
          {testableBindings.map((binding) => <option key={binding.id} value={binding.id}>{binding.status === 'active' ? '当前生效' : binding.status === 'ready' ? '就绪配置' : '草稿配置'} · 版本 {binding.config_version} · {binding.model_name}</option>)}
        </select>
      </label>
      <div className="grid gap-4 lg:grid-cols-2">
        <TextArea label="样本 A" value={textA} busy={busy} onChange={setTextA} />
        <TextArea label="样本 B" value={textB} busy={busy} onChange={setTextB} />
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" disabled={busy} onClick={() => void run()} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">{busy ? '计算中' : '计算相似度'}</button>
      </div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {result ? <SimilarityResult result={result} /> : null}
    </section>
  )
}

function TextArea({ label, value, busy, onChange }: { label: string; value: string; busy: boolean; onChange: (value: string) => void }) {
  const id = label === '样本 A' ? 'embedding-sample-a' : 'embedding-sample-b'
  return <div className="grid gap-1"><label htmlFor={id} className="text-sm">{label}</label><textarea id={id} value={value} maxLength={4000} disabled={busy} onChange={(event) => onChange(event.target.value)} className="min-h-36 rounded-lg border border-slate-300 p-3" /><p className="text-xs text-slate-500" aria-live="polite">{value.length}/4000 字符</p></div>
}

function SimilarityResult({ result }: { result: EmbeddingSimilarityDto }) {
  const label = result.decision === 'auto_duplicate'
    ? '达到自动重复阈值'
    : result.decision === 'similar_candidate'
      ? '建议复核'
      : '未达候选阈值'
  const tone = result.decision === 'similar_candidate'
    ? 'bg-amber-50 text-amber-900'
    : result.decision === 'auto_duplicate'
      ? 'bg-slate-100 text-slate-900'
      : 'bg-slate-50 text-slate-700'
  return (
    <section role="region" aria-label="试算结果" aria-live="polite" className="rounded-xl border border-slate-200 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="font-semibold text-slate-950">试算结果</h3>
          <p className="mt-1 text-sm text-slate-600">相似度 {result.similarity.toFixed(4)}</p>
        </div>
        <span className={`rounded-full px-3 py-1 text-sm font-medium ${tone}`}>{label}</span>
      </div>
      <p className="mt-3 text-sm text-slate-800">{result.notice}</p>
      <p className="mt-2 text-sm text-slate-600">阈值：建议复核 {result.thresholds.similar_candidate.toFixed(4)} · 自动重复 {result.thresholds.auto_duplicate.toFixed(4)}</p>
      <p className="mt-2 text-xs text-slate-500">配置版本 {result.config_version} · 策略版本 {result.policy_version} · {result.dimensions} 维 · {result.duration_ms}ms</p>
      {!result.is_calibrated ? <p className="mt-2 text-xs text-amber-800">当前模型版本尚无阈值校准记录。</p> : null}
    </section>
  )
}
