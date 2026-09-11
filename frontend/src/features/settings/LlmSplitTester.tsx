'use client'

import { useEffect, useRef, useState } from 'react'
import { runLlmSplitTest, type LlmBindingDto, type LlmPlaygroundDto } from '@/lib/api'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { toErrorView } from '@/lib/view-models/errors'
import { SafeModelPreview } from './SafeModelPreview'

const TESTABLE = new Set(['draft', 'ready', 'active'])
const VALIDATION_ERRORS: Record<string, string> = {
  OUTPUT_TRUNCATED: '输出截断：结果不完整，未通过结构校验。',
  SPLIT_SCHEMA_INVALID: '结构校验失败：JSON 可解析不代表题目结构有效。',
  SPLIT_SOURCE_INVALID: '来源校验失败：模型返回了无效的原文范围。',
  SPLIT_COVERAGE_GAP: '来源校验失败：存在未覆盖的原文。',
  SPLIT_BOUNDARY_INCOMPLETE: '来源校验失败：题目边界不完整。',
}

export function LlmSplitTester({ bindings }: { bindings: LlmBindingDto[] }) {
  const eligible = bindings.filter((b) => b.purpose === 'llm_analyzer' && b.enabled && b.namespace_state === 'trusted' && TESTABLE.has(b.status))
  const [selectedId, setSelectedId] = useState('')
  const [content, setContent] = useState('')
  const [result, setResult] = useState<LlmPlaygroundDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const running = useRef(false)
  const requests = useLatestRequest()
  const binding = selectedId ? eligible.find((b) => b.id === selectedId) : eligible.find((b) => b.status === 'active') || eligible[0]
  useEffect(() => () => requests.invalidate(), [requests])

  const run = async () => {
    if (running.current || !binding) return
    if (!content.trim() || [...content].length > 8000) {
      setError('请填写 1–8000 字符的试卷文本。')
      return
    }
    running.current = true
    setBusy(true)
    setError(null)
    setResult(null)
    const request = requests.next()
    try {
      const next = await runLlmSplitTest({ binding_id: binding.id, content, mode: 'split' })
      if (request.isCurrent()) setResult(next)
    } catch (requestError) {
      if (request.isCurrent()) setError(toErrorView(requestError).message)
    } finally {
      running.current = false
      if (request.isCurrent()) setBusy(false)
    }
  }

  return <section aria-label="大模型切题试算" className="space-y-4">
    <p className="text-sm text-slate-600">仅试算，未修改题库。</p>
    <p className="text-sm text-slate-600">只测试当前选定版本，不调用备用；正文和结果仅保留在本页内存。草稿试算不会获得正式启用资格。</p>
    {!eligible.length ? <p className="rounded-lg bg-slate-50 p-3">尚无可用于试算的切题大模型配置。</p> : null}
    <label className="grid gap-1 text-sm">切题配置版本<select className="rounded-lg border border-slate-300 p-2" value={binding?.id || ''} disabled={busy || !eligible.length} onChange={(event) => { setSelectedId(event.target.value); setResult(null); setError(null) }}>
      {!binding ? <option value="">请选择可用配置</option> : null}
      {eligible.map((b) => <option key={b.id} value={b.id}>{b.status === 'active' ? '当前生效' : b.status === 'ready' ? '就绪配置' : '草稿配置'} · v{b.config_version} · {b.model_name}</option>)}
    </select></label>
    <label className="grid gap-1 text-sm">试卷文本<textarea className="min-h-48 rounded-lg border border-slate-300 p-3" value={content} disabled={busy} onChange={(event) => { setContent(event.target.value); setResult(null) }} /></label>
    <p className="text-xs text-slate-500">{[...content].length}/8000 字符；完整请求仍受服务端输入预算限制。</p>
    <button type="button" disabled={busy || !binding} onClick={() => void run()} className="rounded-lg bg-slate-950 px-4 py-2 text-sm text-white disabled:opacity-50">{busy ? '试算中' : '试算切题'}</button>
    {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
    {result ? <SplitResult result={result} /> : null}
  </section>
}

function SplitResult({ result }: { result: LlmPlaygroundDto }) {
  const valid = result.evaluation_only && result.json_valid && result.schema_valid && !result.output_truncated && !result.error_code && result.parsed_json
  const questions = valid && Array.isArray(result.parsed_json?.questions) ? result.parsed_json.questions : []
  const preview = questions.map((question, index) => {
    if (!question || typeof question !== 'object') return ''
    const q = question as Record<string, unknown>
    const values = [...(Array.isArray(q.shared_context) ? q.shared_context : []), q.stem, ...(Array.isArray(q.options) ? q.options : []), q.answer, q.explanation]
    const text = values.filter((v): v is string => typeof v === 'string' && Boolean(v)).join('\n\n')
    return `### 题目 ${typeof q.number === 'string' ? q.number : index + 1}\n\n${text}`
  }).join('\n\n')
  return <section aria-label="切题试算结果" className="space-y-3 rounded-lg border border-slate-200 p-4">
    {valid ? <h3 className="font-semibold">结构校验通过</h3> : <p role="alert" className="text-red-700">{VALIDATION_ERRORS[result.output_truncated ? 'OUTPUT_TRUNCATED' : result.error_code || 'SPLIT_SCHEMA_INVALID']}</p>}
    <p className="text-xs text-slate-600">JSON：{result.json_valid ? '可解析' : '不可解析'} · Schema：{valid ? '有效' : '无效'}</p>
    <p className="break-all text-xs text-slate-500">配置 v{result.config_version} · revision {result.revision_id} · {result.prompt_version} / {result.output_schema_version} · {result.duration_ms}ms · 用量 {result.tokens_used === null ? '未知' : result.tokens_used}</p>
    {preview ? <SafeModelPreview content={preview} /> : null}
    <details><summary className="cursor-pointer text-sm">查看结构化结果（文本）</summary><pre className="max-h-96 overflow-auto whitespace-pre-wrap break-all text-xs">{result.parsed_json ? JSON.stringify(result.parsed_json, null, 2) : result.output}</pre></details>
  </section>
}
