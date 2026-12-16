'use client'

import Link from 'next/link'
import { useEffect, useRef, useState } from 'react'
import type { QuestionDto } from '@/lib/api'
import { api } from '@/lib/api/client'
import { getQuestionMetadata, getQuestionMetadataRun, type MetadataCourseScope } from '@/lib/api/question-metadata'
import { isMatrixV2Scheme, metadataDifficultySummary, metadataErrorMessage } from '@/lib/view-models/question-metadata'

type Dimension = 'knowledge' | 'difficulty'
interface Candidate { id: string; number: number; version: number; assessmentId: string; summary: string; eligible: Dimension[] }
interface Outcome { id: string; message: string }
const button = 'rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:opacity-50'

/** 所选题目变化即重建批次，不携带隐藏选择或旧评估。 */
export function MetadataBatchActions({ questions, disabled }: { questions: QuestionDto[]; disabled: boolean }) {
  return <BatchSession key={questions.map((q) => `${q.id}:${q.version}`).join(',')} questions={questions} disabled={disabled} />
}

function BatchSession({ questions, disabled }: { questions: QuestionDto[]; disabled: boolean }) {
  const [scope, setScope] = useState<MetadataCourseScope | ''>('')
  const [busy, setBusy] = useState(false)
  const [outcomes, setOutcomes] = useState<Outcome[]>([])
  const [candidates, setCandidates] = useState<Candidate[]>([])
  const [selected, setSelected] = useState<string[]>([])
  const [dimension, setDimension] = useState<Dimension>('knowledge')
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
    setCandidates([]); setSelected([])
    setOutcomes(data.items.map((item) => ({ id: item.question_id, message: item.result === 'accepted' ? '已提交分析' : item.result === 'reused' ? '已复用分析任务' : `未提交：${item.message || item.reason || '请求被拒绝'}` })))
  })
  const preview = () => run(async () => {
    setCandidates([]); setSelected([])
    const next: Candidate[] = []
    const failures: Outcome[] = []
    for (const q of questions) {
      if (!alive()) return
      try {
        const view = await getQuestionMetadata(q.id, signal())
        if (!view.latest_run || view.latest_run.status !== 'succeeded') throw new Error('尚无成功的分析结果')
        const result = await getQuestionMetadataRun(q.id, view.latest_run.id, signal())
        if (result.status !== 'succeeded' || !result.assessment) throw new Error('分析评估不可用')
        const assessment = result.assessment
        const matrixV2 = isMatrixV2Scheme(assessment.difficulty_scheme, assessment.difficulty_dimensions)
        const eligible = (['knowledge', 'difficulty'] as const).filter((key) => {
          if (key === 'difficulty' && !matrixV2) return false
          const state = view.dimensions[key]
          return !state.stale && state.applicability === 'current' && state.review_status !== 'confirmed' && state.current_assessment?.id === result.assessment?.assessment_id
        })
        if (!eligible.length) throw new Error('已确认、已过期或当前评估不一致，请在详情中复核')
        const dimLevels = matrixV2 && assessment.difficulty_dimensions?.length
          ? `（${assessment.difficulty_dimensions.map((item) => `${item.name || item.key} ${item.uncertain ? '不确定' : item.level ?? '待定'}`).join(' / ')}）`
          : ''
        next.push({ id: q.id, number: q.question_number, version: view.version, assessmentId: assessment.assessment_id, eligible,
          summary: `${assessment.knowledge_entries?.map((entry) => entry.stable_id).join('、') || '无知识点'}；${metadataDifficultySummary(assessment, assessment.difficulty_dimensions)}${dimLevels}` })
      } catch (cause) { failures.push({ id: q.id, message: cause instanceof Error && !('response' in cause) ? cause.message : metadataErrorMessage(cause) }) }
    }
    if (alive()) { setCandidates(next); setDimension('knowledge'); setOutcomes(failures) }
  })
  const confirm = () => run(async () => {
    const results: Outcome[] = []
    for (const candidate of candidates.filter((item) => selected.includes(item.id) && item.eligible.includes(dimension))) {
      if (!alive()) return
      try {
        await api.post(`/questions/${encodeURIComponent(candidate.id)}/metadata-decisions`, {
          question_version: candidate.version,
          decisions: [{ dimension, action: 'confirm', assessment_id: candidate.assessmentId, reason: '题库批量逐项勾选确认' }],
        }, { signal: signal() })
        results.push({ id: candidate.id, message: `${dimension === 'knowledge' ? '知识点' : '难度'}已人工确认` })
      } catch (cause) { results.push({ id: candidate.id, message: `未确认：${metadataErrorMessage(cause)}；请刷新后重新复核` }) }
    }
    if (alive()) { setOutcomes(results); setCandidates([]); setSelected([]) }
  })
  return <section aria-label="批量元数据分析" className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
    <h2 className="font-semibold">批量元数据分析</h2>
    <p className="text-sm text-slate-600">仅处理当前页所选题目，最多 20 题；分析不会自动应用。人工确认未校准难度结果不代表规则已校准。</p>
    {questions.length > 20 ? <p role="alert">最多选择 20 题。</p> : null}
    <div className="flex flex-wrap items-center gap-2">
      <label>批量课程范围 <select className={button} value={scope} disabled={blocked} onChange={(event) => { setScope(event.target.value as MetadataCourseScope | ''); requestKey.current = null }}>
        <option value="">请选择并确认高中范围</option><option value="hs_required">高中数学必修</option><option value="hs_required_plus_selective">高中数学必修与选择性必修</option>
      </select></label>
      <button type="button" className={button} disabled={blocked || !scope} onClick={() => void analyze()}>分析所选题目</button>
      <button type="button" className={button} disabled={blocked} onClick={() => void preview()}>预览可确认结果</button>
    </div>
    {busy ? <p role="status">正在逐题处理…</p> : null}
    {error ? <p role="alert" className="text-red-700">{error}</p> : null}
    {candidates.length ? <div className="space-y-2">
      <label>确认维度 <select className={button} value={dimension} disabled={busy} onChange={(event) => { setDimension(event.target.value as Dimension); setSelected([]) }}><option value="knowledge">知识点</option>{candidates.some(item => item.eligible.includes('difficulty')) && <option value="difficulty">难度</option>}</select></label>
      <p className="text-sm">请逐项核对后勾选；证据和详细维度可在题目详情查看。</p>
      {candidates.map((item) => <div key={item.id} className="rounded border border-slate-200 p-3 text-sm">
        <label><input type="checkbox" disabled={busy || !item.eligible.includes(dimension)} checked={selected.includes(item.id)} onChange={(event) => setSelected((old) => event.target.checked ? [...old, item.id] : old.filter((id) => id !== item.id))} /> 确认题目 {item.number}</label>
        <p>{item.summary}</p><Link className="text-indigo-700 underline" href={`/questions/${encodeURIComponent(item.id)}`}>查看题目 {item.number} 的证据</Link>
      </div>)}
      <button type="button" className={button} disabled={blocked || !selected.length} onClick={() => void confirm()}>确认已勾选的{dimension === 'knowledge' ? '知识点' : '难度'}</button>
    </div> : null}
    {outcomes.length ? <ul aria-label="批量元数据结果" className="space-y-1 text-sm">{outcomes.map((item, index) => <li key={`${item.id}:${index}`}>题目 {questions.find((q) => q.id === item.id)?.question_number ?? item.id}：{item.message}</li>)}</ul> : null}
  </section>
}
