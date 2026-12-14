'use client'

import Link from 'next/link'
import { useEffect, useRef, useState } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { QuestionContent } from '@/components/QuestionContent'
import { getQuestionProcessing, requestQuestionProcessing, type QuestionDto, type QuestionProcessingDto, type ProcessingFeatureCardDto } from '@/lib/api'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'
import { processingLabel, scopeLabel } from '@/lib/view-models/question-processing'
import { AnalysisPanel } from './AnalysisPanel'

const BUTTON = 'rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium hover:bg-slate-50 disabled:opacity-50'
const ACTIVE = new Set(['queued', 'running'])

/** 独立派生卡；会话按题目/版本隔离，不因切题保留弹窗、错误或在途响应。 */
export function QuestionProcessingPanel({ question }: { question: QuestionDto }) {
  return <ProcessingSession key={`${question.id}:${question.version}`} question={question} />
}

function ProcessingSession({ question }: { question: QuestionDto }) {
  const [state, setState] = useState<QuestionProcessingDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const request = useRef(0)
  const retryKey = useRef<string | null>(null)
  const controller = useRef<AbortController | null>(null)
  const visible = state?.question_id === question.id && state.version === question.version ? state : null
  const versionChanged = state?.question_id === question.id && state.version !== question.version

  useEffect(() => {
    const abort = new AbortController()
    controller.current = abort
    const generation = ++request.current
    const read = async () => {
      try {
        const result = await getQuestionProcessing(question.id, abort.signal)
        if (abort.signal.aborted || generation !== request.current) return
        setState(result); setError(null)
      } catch (cause) { if (!abort.signal.aborted && generation === request.current) setError(toErrorView(cause).message) }
    }
    void read()
    return () => { abort.abort(); request.current += 1 }
  }, [question.id, question.version])

  const refresh = async () => {
    const signal = controller.current?.signal
    const generation = ++request.current
    const current = () => !signal?.aborted && generation === request.current
    setBusy(true); setError(null)
    try {
      const result = await getQuestionProcessing(question.id, signal)
      if (current()) setState(result)
    } catch (cause) { if (current()) setError(toErrorView(cause).message) }
    finally { if (current()) setBusy(false) }
  }
  const submit = async () => {
    if (!visible || busy) return
    const signal = controller.current?.signal
    const generation = ++request.current
    const current = () => !signal?.aborted && generation === request.current
    setBusy(true); setError(null); setNotice(null)
    retryKey.current ||= crypto.randomUUID()
    try {
      const result = await requestQuestionProcessing(question.id, { version: visible.version, input_hash: visible.input_hash, idempotency_key: retryKey.current }, signal)
      if (!current()) return
      setState(result); setConfirm(false); retryKey.current = null
      if (result.dispatch_pending) setNotice('任务已持久保存，后台会自动补投；无需重复点击。')
    } catch (cause) {
      if (current()) setError(toErrorView(cause).message)
    } finally { if (current()) setBusy(false) }
  }
  // GET 轮询无副作用，复用隐藏/离线暂停及错误退避，提交或刷新使旧响应失效。
  usePolling(Boolean(visible && ACTIVE.has(visible.status) && !busy), async () => {
    const signal = controller.current?.signal
    const generation = ++request.current
    const current = () => !signal?.aborted && generation === request.current
    try {
      const result = await getQuestionProcessing(question.id, signal)
      if (current()) { setState(result); setError(null) }
      return true
    } catch (cause) {
      if (current()) setError(toErrorView(cause).message)
      return false
    }
  })

  const card = visible?.run?.result
  const historical = visible?.status === 'stale' || (visible?.run && visible.run.input_hash !== visible.input_hash)
  const summary = card && !historical && !error && visible?.status === 'ready'
    ? [card.knowledge.find((entry) => entry.role === 'core')?.name, card.methods[0]?.name,
      card.steps.length ? `${card.steps.length} 步` : null].filter(Boolean).join(' · ')
    : ''
  return <AnalysisPanel
    label="题目初加工" title="题意与解法" description={summary || '梳理已知条件、解题步骤和关键转折'}
    status={error ? '读取失败' : visible ? processingLabel(visible.status) : versionChanged ? '题目已变更' : '正在读取'}
    attention={Boolean(error || versionChanged || historical || visible?.status === 'failed' || visible?.status === 'needs_review')}
  >
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="text-sm text-slate-600">分析结果独立保存，不改写原题、知识点或审核结论。</p>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={BUTTON} disabled={busy} onClick={() => void refresh()}>刷新加工状态</button>
        <button type="button" className={BUTTON} disabled={busy || !visible || ACTIVE.has(visible.status)} onClick={() => setConfirm(true)}>{!visible?.run ? '分析此题' : '重新分析'}</button>
      </div>
    </div>
    {error ? <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</p> : null}
    {versionChanged ? <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">题目已被其他操作更新，请刷新整个详情页后再分析，避免使用旧内容。</p> : null}
    {notice ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{notice}</p> : null}
    {visible?.status === 'pending' && <p className="text-sm text-slate-500">此题尚未加工。打开页面不会触发模型调用。</p>}
    {visible && ACTIVE.has(visible.status) ? <p role="status" className="text-sm text-indigo-700">{visible.status === 'queued' ? '持久任务已排队，等待后台领取。' : '后台正在处理，状态将自动刷新。'} 尝试 {visible.run?.attempts || 0} 次。</p> : null}
    {visible?.status === 'needs_review' ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">此卡含缺失、冲突、未匹配概念或适用范围不确定性，仅作为待复核建议，不等于人工确认结论。</p> : null}
    {visible?.run?.error_message ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{visible.run.error_message} <Link href={visible.settings_url} className="underline">前往模型服务中心</Link></p> : null}
    {historical ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">以下为旧输入的历史结果，已退出有效检索。请重新分析当前内容。</p> : null}
    {card ? <FeatureCard card={card} /> : null}
    {visible && <details className="space-y-2 text-xs text-slate-500">
      <summary className="w-fit cursor-pointer text-sm font-medium hover:text-slate-900">运行详情</summary>
      {visible?.run ? <div className="space-y-1 break-all text-xs text-slate-500"><p>模型：{visible.run.model?.model_name || '创建任务时未配置'} · 流程版本 {visible.run.model?.process_policy_version ?? '无'} · 协议 {visible.run.protocol_version} · 目录 {visible.run.catalog_version || '创建任务时不可用'}</p><p>任务 {visible.run.id} · 创建 {new Date(visible.run.created_at).toLocaleString('zh-CN')}{visible.run.finished_at ? ` · 结束 ${new Date(visible.run.finished_at).toLocaleString('zh-CN')}` : ''}</p></div> : null}
      {!ACTIVE.has(visible.status) ? <p className="text-xs text-slate-500">派生语义索引：{visible.index_status === 'ready' ? '可用' : '不可用'}{visible.index_error ? ` · ${visible.index_error}` : ''} {visible.index_status !== 'ready' ? <Link href={visible.settings_url} className="text-indigo-700 underline">检查向量模型</Link> : null}</p> : null}
    </details>}
    <ConfirmDialog open={confirm} title={visible?.run ? '确认重新分析此题' : '确认分析此题'} description="任务使用当前审核与分析模型生成特征卡，向量模型可用时生成语义索引，可能产生模型费用。已有历史保留，旧检索投影在排队时失效。" confirmLabel="开始分析" busy={busy} onCancel={() => setConfirm(false)} onConfirm={() => void submit()} />
  </AnalysisPanel>
}

function TextList({ title, items }: { title: string; items: string[] }) {
  return items.length ? <div><h4 className="text-xs font-semibold text-slate-500">{title}</h4><ul className="mt-1 list-inside list-disc space-y-1 text-sm">{items.map((text, i) => <li key={i}><QuestionContent text={text} className="inline" /></li>)}</ul></div> : null
}
function Evidence({ refs }: { refs: string[] }) { return <span className="ml-2 break-all font-mono text-xs text-slate-400">证据 {refs.join('、')}</span> }
function FeatureCard({ card }: { card: ProcessingFeatureCardDto }) {
  const roles = { core: '核心', auxiliary: '辅助', tool: '工具前置' }
  return <div className="space-y-5 border-t border-slate-100 pt-4">
    <div><h3 className="text-sm font-semibold">完整性与可靠性 · {{ analyzable: '可分析', missing: '存在缺失', needs_review: '待复核' }[card.completeness.status]}</h3>
      <TextList title="结论依据" items={card.completeness.reasons} /><TextList title="缺失项" items={card.completeness.missing} /><TextList title="冲突" items={card.completeness.conflicts} />
    </div>
    <div className="grid gap-4 sm:grid-cols-2"><h3 className="text-sm font-semibold sm:col-span-2">数学题意</h3>
      <TextList title="对象" items={card.meaning.objects} /><TextList title="表征" items={card.meaning.representations} /><TextList title="变量与范围" items={card.meaning.variables} /><TextList title="量词" items={card.meaning.quantifiers} /><TextList title="条件" items={card.meaning.conditions} /><TextList title="目标" items={[card.meaning.goal]} /><TextList title="固定关系" items={card.meaning.fixed_relations} /><TextList title="变化关系" items={card.meaning.varying_relations} />
    </div>
    {card.steps.length > 0 && (
      <section aria-label="解题步骤">
        <h3 className="text-sm font-semibold">解题步骤</h3>
        <ol className="mt-2 space-y-3">
          {card.steps.map((step, index) => {
            const points = card.turning_points.filter((point) => point.step_id === step.id)
            return <li key={step.id} className="space-y-2 rounded-xl bg-slate-50 p-4 text-sm">
              <div className="flex items-center gap-2">
                <span className="font-semibold text-slate-800">第 {index + 1} 步</span>
                <span className="text-xs text-indigo-700">{step.evidence_type === 'source' ? '原解析' : '模型推导'}</span>
              </div>
              <TextList title="用到的条件" items={step.prerequisites} />
              <QuestionContent text={step.action} className="leading-7" />
              {points.map((point, i) => (
                <div key={i} className="rounded-lg border-l-2 border-indigo-400 bg-indigo-50 p-3">
                  <h4 className="mb-1 text-xs font-semibold text-indigo-800">关键转折</h4>
                  <QuestionContent text={point.description} />
                </div>
              ))}
              <details className="text-xs text-slate-500">
                <summary className="w-fit cursor-pointer">查看依据</summary>
                <p className="mt-1">{step.id}{step.depends_on.length > 0 && ` · 依赖 ${step.depends_on.join('、')}`}</p>
                <Evidence refs={step.evidence_refs} />
                {points.map((point, i) => (
                  <p key={i}>转折依据<Evidence refs={point.evidence_refs} /></p>
                ))}
              </details>
            </li>
          })}
        </ol>
      </section>
    )}
    {card.turning_points.filter((point) => !card.steps.some((step) => step.id === point.step_id)).map((point, i) => (
      <div key={i} className="rounded-lg bg-amber-50 p-3 text-sm">
        <h4 className="font-medium">关键转折 · 步骤待核对（{point.step_id}）</h4>
        <QuestionContent text={point.description} /><Evidence refs={point.evidence_refs} />
      </div>
    ))}
    <div className="grid gap-4 sm:grid-cols-2"><div><h3 className="text-sm font-semibold">知识点（受控目录）</h3><ul className="mt-2 space-y-2">{card.knowledge.map((entry) => <li key={entry.stable_id} className="text-sm">{entry.name} · {roles[entry.role]}<p className="text-xs text-slate-500">{entry.stable_id} · {scopeLabel(entry.course_scope)}</p><Evidence refs={entry.evidence_refs} /></li>)}</ul></div><div><h3 className="text-sm font-semibold">方法（受控目录）</h3><ul className="mt-2 space-y-2">{card.methods.map((entry) => <li key={entry.stable_id} className="text-sm">{entry.name}<p className="text-xs text-slate-500">{entry.stable_id} · {scopeLabel(entry.course_scope)}</p><Evidence refs={entry.evidence_refs} /></li>)}</ul></div></div>
    <TextList title="未匹配概念" items={card.unmapped_concepts.map((entry) => `${entry.name}（${entry.evidence_refs.join('、')}）`)} />
    <div><h3 className="text-sm font-semibold">课程适用范围{card.course_scope.uncertain ? ' · 尚不确定' : ''}</h3><p className="mt-1 text-sm">{card.course_scope.applicable.map(scopeLabel).join('、') || '未确认'}；{card.course_scope.explanation}</p></div>
    <TextList title="仍需人工确认" items={card.uncertainties} />
    <div className="rounded-lg bg-indigo-50/60 p-3"><h3 className="text-xs font-semibold text-indigo-800">检索摘要</h3><QuestionContent text={card.retrieval_summary} className="mt-1 text-sm" /></div>
  </div>
}
