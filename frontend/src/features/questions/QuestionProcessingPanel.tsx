'use client'

import { RefreshCw } from 'lucide-react'
import Link from 'next/link'
import { createPortal } from 'react-dom'
import { GenerationElapsed } from './GenerationElapsed'
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { QuestionContent } from '@/components/QuestionContent'
import { decideSolutionPreview, getQuestionProcessing, requestQuestionProcessing, type QuestionDto, type ProcessingFeatureCardDto, type QuestionProcessingDto, type ProcessingSolutionCardDto } from '@/lib/api'
import { Explanation } from '@/features/papers/Explanation'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'

const BUTTON = 'rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium hover:bg-slate-50 disabled:opacity-50'
const ACTIVE = new Set(['queued', 'running'])
const AI_SOLUTION_FIELDS = ['answer', 'analysis', 'solution', 'key_point'] as const

function hasVerifiedHistoricalAi(question: QuestionDto) {
  return AI_SOLUTION_FIELDS.some((key) => {
    const text = question[`${key}_text`]
    const entry = question.content_provenance?.[key]
    return Boolean(text?.trim() && entry?.source === 'ai_generated' && typeof entry.content_hash === 'string' && entry.content_hash.trim())
  })
}

/** AI 生成流程。会话按题目/版本隔离，不因切题保留弹窗、错误或在途响应。 */
export function QuestionProcessingPanel(props: ProcessingProps) {
  return <ProcessingSession key={`${props.question.id}:${props.question.version}`} {...props} />
}

interface ProcessingProps {
  question: QuestionDto
  onQuestionChanged?: () => Promise<void>
  expanded?: boolean
  onExpand?: () => void
  metadataActive?: boolean
  onActiveChange?: (active: boolean) => void
  onDecidingChange?: (deciding: boolean) => void
  onFeatureCard?: (card: ProcessingFeatureCardDto | undefined) => void
  headerActionTarget?: HTMLDivElement | null
  children?: (appliedFields?: string[], hasFormalCard?: boolean) => ReactNode
}

function ProcessingSession({ question, onQuestionChanged, children, expanded = true, onExpand, metadataActive, onActiveChange, onDecidingChange, onFeatureCard, headerActionTarget }: ProcessingProps) {
  const explanationId = useId()
  const previewRef = useRef<HTMLDivElement>(null)
  const [state, setState] = useState<QuestionProcessingDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [decision, setDecision] = useState<'save' | 'discard' | null>(null)
  const [confirm, setConfirm] = useState(false)
  const [medium, setMedium] = useState(false)
  const request = useRef(0)
  const retryKey = useRef<{ hash: string; medium: boolean; preview: boolean; key: string } | null>(null)
  const controller = useRef<AbortController | null>(null)
  const watched = useRef<'idle' | 'active' | 'done'>('idle')
  const visible = state?.question_id === question.id && state.version === question.version ? state : null
  const versionChanged = state?.question_id === question.id && state.version !== question.version
  const shouldReload = versionChanged && state.version > question.version && !!onQuestionChanged

  useEffect(() => {
    if (!shouldReload || !onQuestionChanged) return
    let cancelled = false
    void onQuestionChanged().catch((cause) => {
      if (!cancelled) setError(toErrorView(cause).message)
    })
    return () => { cancelled = true }
  }, [state, shouldReload, onQuestionChanged])

  const visibleStatus = visible?.status
  const preview = visible?.preview_run
  const progressRun = preview ?? visible?.run
  const active = Boolean(visible && (ACTIVE.has(visible.status) || (preview && ACTIVE.has(preview.status))))
  const awaitingDecision = preview?.status === 'ready' || preview?.status === 'needs_review'
  const canGenerate = Boolean(visible && !busy && !active && !metadataActive && !awaitingDecision)
  useEffect(() => {
    if (!visibleStatus) return
    if (ACTIVE.has(visibleStatus)) {
      watched.current = 'active'
      return
    }
    if (watched.current !== 'active' || (visibleStatus !== 'ready' && visibleStatus !== 'needs_review') || !onQuestionChanged) return
    watched.current = 'done'
    let cancelled = false
    void onQuestionChanged().catch((cause) => {
      if (!cancelled) setError(toErrorView(cause).message)
    })
    return () => { cancelled = true }
  }, [visibleStatus, onQuestionChanged])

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
      if (!current()) return
      if (result.preview_run && result.preview_run.id !== preview?.id) retryKey.current = null
      setState(result)
    } catch (cause) { if (current()) setError(toErrorView(cause).message) }
    finally { if (current()) setBusy(false) }
  }
  const hasExistingAi = Boolean(visible?.requires_preview || visible?.run?.result?.final_answer?.text?.trim() || visible?.run?.result?.steps?.length
    || question.pilot_solution || hasVerifiedHistoricalAi(question))
  const submit = async () => {
    if (!visible || !canGenerate) return
    const signal = controller.current?.signal
    const generation = ++request.current
    const current = () => !signal?.aborted && generation === request.current
    setBusy(true); setError(null); setNotice(null)
    if (retryKey.current?.hash !== visible.input_hash || retryKey.current.medium !== medium || retryKey.current.preview !== hasExistingAi) {
      retryKey.current = { hash: visible.input_hash, medium, preview: hasExistingAi, key: crypto.randomUUID() }
    }
    try {
      const result = await requestQuestionProcessing(question.id, {
        version: visible.version, input_hash: visible.input_hash, idempotency_key: retryKey.current.key, mode: 'solution', preview: hasExistingAi,
        ...(medium ? { solution_thinking_level: 'medium' as const } : {}),
      }, signal)
      if (!current()) return
      setState(result); setConfirm(false); setMedium(false); retryKey.current = null
      onExpand?.()
    } catch (cause) {
      if (current()) setError(toErrorView(cause).message)
    } finally { if (current()) setBusy(false) }
  }
  const decide = async (action: 'save' | 'discard') => {
    if (!visible || !preview || busy || active || (action === 'save' && metadataActive)) return
    const signal = controller.current?.signal
    const generation = ++request.current
    const current = () => !signal?.aborted && generation === request.current
    setBusy(true); setDecision(action); setError(null); setNotice(null)
    try {
      const result = await decideSolutionPreview(question.id, preview.id, {
        action, version: visible.version, input_hash: visible.input_hash,
      }, signal)
      if (!current()) return
      retryKey.current = null
      setState(result)
      setNotice(action === 'save' ? '解答已保存。' : '已放弃本次预览，原解答未更改。')
      if (action === 'save' && result.version === question.version) await onQuestionChanged?.()
    } catch (cause) {
      if (current()) setError(toErrorView(cause).message)
    } finally {
      if (current()) { setBusy(false); setDecision(null) }
    }
  }
  // GET 轮询无副作用，复用隐藏/离线暂停及错误退避，提交或刷新使旧响应失效。
  usePolling(active && !busy, async () => {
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

  const run = visible?.run
  const card = run?.result
  const historical = visible?.status === 'stale' || run?.status === 'stale' || Boolean(run && run.input_hash !== visible?.input_hash)
  const failed = visible?.status === 'failed' || run?.status === 'failed'
  const reviewing = visible?.status === 'needs_review' || run?.status === 'needs_review' || (card && card.completeness.status !== 'analyzable')
  const ready = visible?.status === 'ready' && run?.status === 'ready' && !historical && !reviewing
  const occupied = active || (busy && confirm) || decision !== null
  useEffect(() => {
    onDecidingChange?.(decision !== null)
    return () => onDecidingChange?.(false)
  }, [decision, onDecidingChange])
  useEffect(() => {
    onActiveChange?.(occupied)
    return () => onActiveChange?.(false)
  }, [occupied, onActiveChange])

  const confirmDialog = (
    <ConfirmDialog open={confirm} title={hasExistingAi ? '确认重新生成答案与解析' : '确认生成答案与解析'}
      description={hasExistingAi
        ? '新解答会先预览，保存后才替换已有 AI 解答。即使不保存也可能产生模型费用。'
        : '生成后自动保存为 AI 解答，保留原卷和人工编辑内容。可能产生模型费用。'}
      confirmLabel="确认生成" busy={busy} confirmDisabled={metadataActive || Boolean(active)} onCancel={() => { setConfirm(false); setMedium(false) }} onConfirm={() => void submit()}>
      <label className="mt-4 flex items-start gap-2 text-sm text-slate-800">
        <input className="mt-1" type="checkbox" checked={medium} disabled={busy} onChange={(event) => setMedium(event.target.checked)} />
        本次使用中等思考（不勾选则沿用模型配置）
      </label>
      {visible?.settings_url && (
        <p className="mt-2 text-xs text-slate-500">
          如需调整解答模型，可前往 <Link href={visible.settings_url} className="text-[#00786c] underline">模型服务中心</Link>。
        </p>
      )}
      {metadataActive && <p role="status">请等待难度与知识点分析结束。</p>}
      {error && <p role="alert" className="text-sm text-rose-700">{error}</p>}
    </ConfirmDialog>
  )

  const hasFormalCard = Boolean(card && !failed && !historical && !ACTIVE.has(visibleStatus ?? ''))
  const featureCard = hasFormalCard && card && 'knowledge' in card ? card : undefined
  useEffect(() => {
    onFeatureCard?.(featureCard)
    return () => onFeatureCard?.(undefined)
  }, [featureCard, onFeatureCard])
  const showAnswer = Boolean(hasFormalCard && card && (ready || (Boolean(reviewing) && (card.final_answer === null || (card.completeness.status === 'analyzable' && !card.uncertainties.length)))))
  const answerState = card ? resolveCardAnswer(card, showAnswer) : { text: '', warning: null }
  const reviewNotes = card ? [...card.completeness.missing, ...card.completeness.conflicts, ...card.completeness.reasons, ...card.uncertainties] : []
  const triggerButton = awaitingDecision && !active ? (
    <button type="button" onClick={() => {
      onExpand?.()
      requestAnimationFrame(() => previewRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' }))
    }} className="inline-flex min-h-[34px] items-center gap-1.5 whitespace-nowrap rounded-lg border border-[#bfe5df] bg-[#ecf7f4] px-3 py-1.5 text-[13px] font-medium text-[#00786c] hover:bg-[#deeeec]">
      <RefreshCw size={14} />查看解答预览
    </button>
  ) : (
    <button type="button" disabled={!canGenerate} onClick={() => setConfirm(true)}
      className="inline-flex min-h-[34px] items-center gap-1.5 whitespace-nowrap rounded-lg border border-[#bfe5df] bg-white px-3 py-1.5 text-[13px] font-medium text-[#00786c] hover:bg-[#eff7f7] active:bg-[#deeeec] disabled:cursor-not-allowed disabled:opacity-50">
      <RefreshCw size={14} className={active ? 'animate-spin' : ''} />
      {active ? '生成中' : hasExistingAi ? '重新生成解答' : '生成答案与解析'}
    </button>
  )
  return (
    <>
      {headerActionTarget ? createPortal(triggerButton, headerActionTarget) : null}
      <section hidden={!expanded} aria-label="AI 解答内容" className="min-w-0 space-y-4 [overflow-wrap:anywhere]">
        {!headerActionTarget && <div className="flex justify-end">{triggerButton}</div>}
        {!state && !error && !question.pilot_solution && <p role="status" className="text-sm text-[#627585]">正在读取生成状态…</p>}
        {active && (
          <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[#ecf7f4] px-3.5 py-2.5 text-sm text-[#066e63]">
            <div className="space-y-0.5">
              <p className="font-medium">
                {(progressRun?.status ?? visibleStatus) === 'queued' ? '任务已排队，等待后台领取。' : '正在生成答案与解析，状态将自动刷新。'}
              </p>
              {progressRun && (
                <p className="text-xs text-[#00786c]">
                  {progressRun.mode === 'solution' ? '答案与解析' : '完整生成'}
                  <GenerationElapsed key={progressRun.id} created={progressRun.created_at} finished={progressRun.finished_at} active={active} />
                </p>
              )}
              {visible?.dispatch_pending && <p className="text-xs text-[#965317]">任务已保存，后台会自动补投；无需重复点击。</p>}
            </div>
            <button type="button" className="rounded-lg border border-[#bfe5df] bg-white px-2.5 py-1 text-xs font-medium text-[#00786c] hover:bg-[#eff7f7] disabled:opacity-50" disabled={busy} onClick={() => void refresh()}>刷新状态</button>
          </div>
        )}
        {metadataActive && !active && <p className="text-sm text-[#627585]">难度与知识点分析中，请等待任务结束后再生成解答。</p>}
        {error && !confirm && (
          <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-rose-50 px-3.5 py-2.5 text-sm text-rose-700">
            <span>{error}</span>
            <button type="button" className="rounded-md border border-rose-200 bg-white px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50" disabled={busy} onClick={() => void refresh()}>刷新生成状态</button>
          </div>
        )}
        {shouldReload && !error && <p role="status" className="text-sm text-[#627585]">正在同步题目…</p>}
        {versionChanged && (!shouldReload || error) && (
          <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[#fff3e3] px-3.5 py-2.5 text-sm text-[#965317]">
            <span>题目已被其他操作更新，请刷新整个详情页后再生成。</span>
            <button type="button" className="rounded-md border border-amber-300 bg-white px-2.5 py-1 text-xs font-medium text-[#965317] hover:bg-amber-50 disabled:opacity-50" disabled={busy} onClick={() => void refresh()}>刷新生成状态</button>
          </div>
        )}
        {notice && <p role="status" className="text-sm text-[#00786c]">{notice}</p>}
        {preview && !active && visible && (
          <div ref={previewRef}>
            <SolutionPreview run={preview} currentHash={visible.input_hash} busy={busy}
              decision={decision} metadataActive={metadataActive} onDecide={decide} />
          </div>
        )}
        {failed && visible && !preview && (
          <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-rose-50 px-3.5 py-2.5 text-sm text-rose-700">
            <span>生成失败。{run?.error_message}{run?.model?.timeout_seconds != null && `（模型超时设置 ${run.model.timeout_seconds} 秒）`} <Link href={visible.settings_url} className="underline">前往模型服务中心</Link></span>
            <button type="button" className="rounded-md border border-rose-200 bg-white px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50" disabled={busy} onClick={() => void refresh()}>刷新生成状态</button>
          </div>
        )}
        {historical && (
          <div className="space-y-2 rounded-lg bg-[#fff3e3] p-3.5 text-sm text-[#965317]">
            <p><strong>结果已过期</strong>。以下为旧输入的历史结果，请根据当前题目重新生成。</p>
            {card && !failed && !ACTIVE.has(visibleStatus ?? '') && (
              <details className="text-[#192d3d]">
                <summary className="w-fit cursor-pointer text-xs font-medium text-[#965317] underline">查看旧版 AI 解答</summary>
                <div className="question-math-layout mt-3 text-[15px] leading-[1.9]">
                  <Explanation id={`${explanationId}-stale`} pending pilot={{
                    answer: '', entry: card.entry, steps: card.steps.map((step) => step.action),
                    verification: card.verification, pitfall: card.pitfall,
                  }} />
                </div>
              </details>
            )}
          </div>
        )}
        {ready && !card && <p className="text-sm text-[#965317]">未返回生成结果，请刷新生成状态。</p>}
        {hasFormalCard && card && (
          <div className="space-y-3">
            {preview && <h3 className="text-sm font-semibold text-[#627585]">题库当前已保存解答</h3>}
            {reviewing && (
              <div className="space-y-1.5 rounded-lg bg-[#fff3e3] p-3 text-sm text-[#965317]">
                <p>AI 解答存在疑点。</p>
                {reviewNotes.length > 0 && (
                  <details className="text-xs">
                    <summary className="w-fit cursor-pointer font-medium">查看待核对项（{reviewNotes.length}）</summary>
                    <ul className="mt-1 list-inside list-disc space-y-1">
                      {reviewNotes.map((text, i) => <li key={i}><QuestionContent text={text} className="inline" /></li>)}
                    </ul>
                  </details>
                )}
              </div>
            )}
            {answerState.warning && <p className="rounded-lg bg-[#fff3e3] px-3 py-2 text-sm text-[#965317]">{answerState.warning}</p>}
            <div className="question-math-layout text-[15px] leading-[1.9] text-[#192d3d] sm:text-base">
              <Explanation id={explanationId} pending={Boolean(reviewing)} pilot={{
                answer: answerState.text,
                entry: card.entry,
                steps: card.steps.map((step) => step.action),
                verification: card.verification,
                pitfall: card.pitfall,
              }} />
            </div>
          </div>
        )}
        {(visible || error || question.pilot_solution) && children?.(hasFormalCard ? card?.applied_fields : undefined, hasFormalCard)}
        {visible?.status === 'pending' && !preview && !question.pilot_solution && !hasVerifiedHistoricalAi(question) && (
          <p className="text-sm text-[#627585]">暂无 AI 解答</p>
        )}
      </section>
      {confirmDialog}
    </>
  )
}

function resolveCardAnswer(card: ProcessingSolutionCardDto, showAnswer: boolean): { text: string; warning: string | null } {
  if (!showAnswer) return { text: '', warning: null }
  const answer = card.final_answer
  if (answer === undefined) return { text: '', warning: '旧版结果未记录最终答案，可重新生成答案与解析。' }
  if (!answer?.text.trim()) return { text: '', warning: '根据现有信息无法可靠给出答案，请核对题目和解题步骤。' }
  const numbers = answer.step_ids.map((id) => card.steps.findIndex((step) => step.id === id) + 1)
  if (!numbers.length || numbers.includes(0)) return { text: '', warning: '答案缺少可核对的解题步骤，请结合步骤核对。' }
  return { text: answer.text, warning: null }
}

function SolutionPreview({ run, currentHash, busy, decision, metadataActive, onDecide }: {
  run: NonNullable<QuestionProcessingDto['preview_run']>
  currentHash: string
  busy: boolean
  decision: 'save' | 'discard' | null
  metadataActive?: boolean
  onDecide: (action: 'save' | 'discard') => Promise<void>
}) {
  const id = useId()
  const stale = run.status === 'stale' || run.input_hash !== currentHash
  const card = !stale && run.status !== 'failed' ? run.result : null
  const canSave = run.status === 'ready' && card?.completeness.status === 'analyzable'
    && !card.uncertainties.length && Boolean(card.final_answer?.text.trim() && card.steps.length)
  return <section aria-label="新解答预览" className="question-math-layout min-w-0 space-y-4 rounded-xl border border-teal-200 bg-white p-4 sm:p-5">
    <header className="flex flex-wrap items-baseline justify-between gap-2">
      <h3 className="font-semibold text-teal-900">新解答预览 · 未保存</h3>
      <span className="text-xs text-slate-500">{run.model?.model_name}</span>
    </header>
    {stale || run.status === 'failed' ? (
      <p role="alert" className="text-sm text-amber-800">{stale ? '预览已过期。' : '生成失败。'}{run.error_message} 原解答未更改。</p>
    ) : <>
      {!canSave && <div role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
        <p>新解答存在疑点，暂不能保存。</p>
        {card && <TextList title="待核对内容" items={[...card.completeness.missing, ...card.completeness.conflicts, ...card.completeness.reasons, ...card.uncertainties]} />}
      </div>}
      {card && <div className="leading-8"><Explanation id={id} pending={!canSave} pilot={{
        answer: card.final_answer?.text ?? '', entry: card.entry, steps: card.steps.map(step => step.action),
        verification: card.verification, pitfall: card.pitfall,
      }} /></div>}
    </>}
    <footer className="flex flex-wrap items-center justify-end gap-3 border-t border-slate-100 pt-3">
      {canSave && <p className="mr-auto text-xs text-slate-600">关闭后可再查看，原解答保持不变。</p>}
      <button type="button" className={BUTTON} disabled={busy} onClick={() => void onDecide('discard')}>
        {decision === 'discard' ? '正在放弃…' : '不保存'}
      </button>
      {canSave && <button type="button" className="rounded-lg bg-teal-700 px-4 py-2 text-sm font-medium text-white hover:bg-teal-800 disabled:opacity-50"
        disabled={busy || metadataActive} onClick={() => void onDecide('save')}>{decision === 'save' ? '正在保存…' : '保存解答'}</button>}
    </footer>
  </section>
}

function TextList({ title, items }: { title: string; items: string[] }) {
  return items.length ? <div><h4 className="text-xs font-semibold text-slate-500">{title}</h4><ul className="mt-1 list-inside list-disc space-y-1 text-sm">{items.map((text, i) => <li key={i}><QuestionContent text={text} className="inline" /></li>)}</ul></div> : null
}
