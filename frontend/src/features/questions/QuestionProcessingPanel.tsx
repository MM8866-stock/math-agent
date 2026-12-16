'use client'

import Link from 'next/link'
import { GenerationElapsed } from './GenerationElapsed'
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { QuestionContent } from '@/components/QuestionContent'
import { decideSolutionPreview, getQuestionProcessing, requestQuestionProcessing, type QuestionDto, type QuestionProcessingDto, type ProcessingFeatureCardDto, type ProcessingSolutionCardDto } from '@/lib/api'
import { Explanation } from '@/features/papers/Explanation'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'
import { solutionEntry } from '@/lib/view-models/solution-entry'
import { metadataScopeLabels } from '@/lib/view-models/question-metadata'
import { scopeLabel } from '@/lib/view-models/question-processing'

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
  metadataActionsRef?: (element: HTMLDivElement | null) => void
  children?: (appliedFields?: string[]) => ReactNode
}

function ProcessingSession({ question, onQuestionChanged, children, expanded = true, onExpand, metadataActive, onActiveChange, onDecidingChange, metadataActionsRef }: ProcessingProps) {
  const [state, setState] = useState<QuestionProcessingDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [decision, setDecision] = useState<'save' | 'discard' | null>(null)
  const [confirm, setConfirm] = useState(false)
  const [medium, setMedium] = useState(false)
  const request = useRef(0)
  const retryKey = useRef<{ hash: string; medium: boolean; key: string } | null>(null)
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
  const submit = async () => {
    if (!visible || !canGenerate) return
    const signal = controller.current?.signal
    const generation = ++request.current
    const current = () => !signal?.aborted && generation === request.current
    setBusy(true); setError(null); setNotice(null)
    if (retryKey.current?.hash !== visible.input_hash || retryKey.current.medium !== medium) {
      retryKey.current = { hash: visible.input_hash, medium, key: crypto.randomUUID() }
    }
    try {
      const result = await requestQuestionProcessing(question.id, {
        version: visible.version, input_hash: visible.input_hash, idempotency_key: retryKey.current.key, mode: 'solution', preview: true,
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
  return <div className="mt-4 min-w-0 space-y-3 [overflow-wrap:anywhere]">
    <div className="grid gap-3 sm:grid-cols-2">
      <div className="min-w-0 space-y-2 text-sm text-slate-600">
        <button type="button" className="w-full rounded-lg bg-indigo-600 px-3 py-2 font-medium text-white hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-700 enabled:active:bg-indigo-800 disabled:cursor-not-allowed disabled:opacity-50"
          disabled={!canGenerate} onClick={() => setConfirm(true)}>生成答案与解析</button>
        {metadataActive ? <p>难度与知识点分析中，请等待任务结束后再生成解答。</p> : active ? (
          <p role="status" className="text-indigo-700">{(progressRun?.status ?? visibleStatus) === 'queued' ? '任务已排队，等待后台领取。' : '正在生成，状态将自动刷新。'}</p>
        ) : awaitingDecision ? <p role="status">请先选择保存或放弃本次预览。</p> : <p>先预览，再决定是否保存。保留原文和人工编辑，不生成难度与知识点。</p>}
        {progressRun && <p className="text-xs">{progressRun.mode === 'solution' ? '答案与解析' : '完整生成'}<GenerationElapsed key={progressRun.id} created={progressRun.created_at} finished={progressRun.finished_at} active={active} /></p>}
      </div>
      {metadataActionsRef && <div className="min-w-0 space-y-2 text-sm text-slate-600" ref={metadataActionsRef} />}
    </div>
    {(expanded || error || failed || versionChanged) && <button type="button" className={BUTTON} disabled={busy} onClick={() => void refresh()}>刷新生成状态</button>}
    {!state && !error && <p role="status" className="text-sm text-slate-500">正在读取生成状态…</p>}
    {error && !confirm && <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</p>}
    {shouldReload && !error && <p role="status" className="text-sm text-slate-500">正在同步题目…</p>}
    {versionChanged && (!shouldReload || error) && <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">题目已被其他操作更新，请刷新整个详情页后再生成。</p>}
    {visible?.dispatch_pending && active && <p role="status" className="text-sm text-amber-800">任务已保存，后台会自动补投；无需重复点击。</p>}
    {notice && <p role="status" className="text-sm text-teal-800">{notice}</p>}
    {preview && !active && visible && <SolutionPreview run={preview} currentHash={visible.input_hash} busy={busy}
      decision={decision} metadataActive={metadataActive} onDecide={decide} />}
    {visible?.status === 'pending' && !preview && (
      <p className="text-sm text-slate-500">
        {question.pilot_solution
          ? '已有导入 AI 解析；题库暂无正式生成任务，打开页面不会触发模型调用。'
          : hasVerifiedHistoricalAi(question)
            ? '已有历史 AI 解答；题库暂无正式生成任务，打开页面不会触发模型调用。'
            : '此题尚未生成 AI 答案。打开页面不会触发模型调用。'}
      </p>
    )}
    {failed && visible && !preview && <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700">生成失败。{run?.error_message}{run?.model?.timeout_seconds != null && `（模型超时设置 ${run.model.timeout_seconds} 秒）`} <Link href={visible.settings_url} className="underline">前往模型服务中心</Link></p>}
    <section hidden={!expanded} aria-label="AI 生成流程" className="space-y-4">
    {preview && card && <h3 className="text-sm font-semibold text-slate-700">题库原有解答</h3>}
    {historical && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800"><strong>结果已过期</strong>。以下为旧输入的历史结果，请根据当前题目重新生成。</p>}
    {reviewing && !historical && !failed && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">待复核。以下内容存在缺失或不确定之处，仅供参考，不等于人工确认结论。</p>}
    {ready && !card && <p className="text-sm text-amber-800">未返回生成结果，请刷新生成状态。</p>}
    {card && !failed && !ACTIVE.has(visibleStatus ?? '') && (historical
      ? <details><summary className="cursor-pointer text-sm">查看历史题意与解法</summary><FeatureCard card={card} showAnswer={false} /></details>
      : <FeatureCard card={card} showAnswer={ready || (Boolean(reviewing) && (card.final_answer === null || (card.completeness.status === 'analyzable' && !card.uncertainties.length)))} />)}
    {(visible || error) && children?.(!historical && !failed && !ACTIVE.has(visibleStatus ?? '') ? card?.applied_fields : undefined)}
    {visible && <details className="space-y-2 text-xs text-slate-500">
      <summary className="w-fit cursor-pointer text-sm font-medium hover:text-slate-900">{preview ? '题库原有任务详情' : '运行详情'}</summary>
      {visible?.run ? <div className="space-y-1 break-all text-xs text-slate-500"><p>模型：{visible.run.model?.model_name || '创建任务时未配置'}{run?.model?.timeout_seconds != null && ` · 超时 ${run.model.timeout_seconds} 秒`}{run?.model?.thinking_level && ` · 思考等级 ${run.model.thinking_level}`} · 流程版本 {visible.run.model?.process_policy_version ?? '无'} · 协议 {visible.run.protocol_version}{visible.run.mode !== 'solution' && ` · 目录 ${visible.run.catalog_version || '创建任务时不可用'}`}</p><p>任务 {visible.run.id} · 创建 {new Date(visible.run.created_at).toLocaleString('zh-CN')}{visible.run.finished_at ? ` · 结束 ${new Date(visible.run.finished_at).toLocaleString('zh-CN')}` : ''}</p></div> : null}
      {!ACTIVE.has(visible.status) ? <p className="text-xs text-slate-500">派生语义索引：{visible.index_status === 'ready' ? '可用' : '不可用'}{visible.index_error ? ` · ${visible.index_error}` : ''} {visible.index_status !== 'ready' ? <Link href={visible.settings_url} className="text-indigo-700 underline">检查向量模型</Link> : null}</p> : null}
    </details>}
    </section>
    <ConfirmDialog open={confirm} title={run ? '确认重新生成答案与解析' : '确认生成答案与解析'}
      description="新解答会先显示预览。选择保存后才会更新 AI 解答和检索索引，保留原文与人工编辑。不会生成难度与知识点。生成预览会调用解答模型及可用的向量模型，即使不保存也可能产生模型费用。"
      confirmLabel="确认生成" busy={busy} confirmDisabled={metadataActive || Boolean(active)} onCancel={() => { setConfirm(false); setMedium(false) }} onConfirm={() => void submit()}>
      <label className="mt-4 flex items-start gap-2 text-sm text-slate-800">
        <input className="mt-1" type="checkbox" checked={medium} disabled={busy} onChange={(event) => setMedium(event.target.checked)} />
        本次使用中等思考（不勾选则沿用模型配置）
      </label>
      {metadataActive && <p role="status">请等待难度与知识点分析结束。</p>}
      {error && <p role="alert" className="text-sm text-rose-700">{error}</p>}
    </ConfirmDialog>
  </div>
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
        <p>新解答需要复核，暂不能保存。可选择“不保存”后重新生成。</p>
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
function NoteBlock({ title, text, tone = 'slate' }: { title: string; text?: string | null; tone?: 'slate' | 'indigo' | 'amber' }) {
  if (!text?.trim()) return null
  const styles = {
    slate: { box: 'bg-slate-50', title: 'text-slate-900' },
    indigo: { box: 'bg-indigo-50/70', title: 'text-indigo-900' },
    amber: { box: 'bg-amber-50/70', title: 'text-amber-900' },
  }[tone]
  return <section aria-label={title} className={`space-y-1.5 rounded-xl p-4 ${styles.box}`}>
    <h3 className={`text-sm font-semibold ${styles.title}`}>{title}</h3>
    <QuestionContent text={text} className="text-sm leading-7 text-slate-800" />
  </section>
}
function Evidence({ refs }: { refs: string[] }) { return <span className="ml-2 break-all font-mono text-xs text-slate-400">证据 {refs.join('、')}</span> }
function FinalAnswer({ card }: { card: ProcessingSolutionCardDto }) {
  const answer = card.final_answer
  if (answer === undefined) return <p className="text-sm text-slate-600">旧版结果未记录最终答案。可重新生成答案与解析。</p>
  if (!answer?.text.trim()) return <p className="text-sm text-amber-800">根据现有信息无法可靠给出答案，请核对题目和解题步骤。</p>
  const numbers = answer.step_ids.map((id) => card.steps.findIndex((step) => step.id === id) + 1)
  if (!numbers.length || numbers.includes(0)) return <p className="text-sm text-amber-800">答案缺少可核对的解题步骤，需人工复核。</p>
  return <section aria-label="AI 答案" className="space-y-2 rounded-xl bg-indigo-50 p-4">
    <h3 className="text-sm font-semibold text-indigo-900">AI 答案</h3>
    <QuestionContent text={answer.text} className="leading-7" />
    <p className="text-xs text-indigo-800">由{numbers.map((n) => `第 ${n} 步`).join('、')}得出</p>
  </section>
}

function FeatureCard({ card, showAnswer }: { card: ProcessingSolutionCardDto | ProcessingFeatureCardDto; showAnswer: boolean }) {
  const roles = { core: '核心', auxiliary: '辅助', tool: '工具前置' }
  return <div className="space-y-5 border-t border-slate-100 pt-4">
    <div><h3 className="text-sm font-semibold">题目信息 · {{ analyzable: '可分析', missing: '存在缺失', needs_review: '待复核' }[card.completeness.status]}</h3>
      <TextList title="结论依据" items={card.completeness.reasons} /><TextList title="缺失项" items={card.completeness.missing} /><TextList title="冲突" items={card.completeness.conflicts} />
    </div>
    <div className="grid gap-4 sm:grid-cols-2"><h3 className="text-sm font-semibold sm:col-span-2">理解题意</h3>
      <TextList title="对象" items={card.meaning.objects} /><TextList title="表征" items={card.meaning.representations} /><TextList title="变量与范围" items={card.meaning.variables} /><TextList title="量词" items={card.meaning.quantifiers} /><TextList title="条件" items={card.meaning.conditions} /><TextList title="目标" items={[card.meaning.goal]} /><TextList title="固定关系" items={card.meaning.fixed_relations} /><TextList title="变化关系" items={card.meaning.varying_relations} />
    </div>
    <NoteBlock title="思路点睛" text={solutionEntry(card.entry, card.steps.map(step => step.action))} tone="indigo" />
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
    <NoteBlock title="验算" text={card.verification} tone="slate" />
    <NoteBlock title="易错点" text={card.pitfall} tone="amber" />
    {showAnswer && <FinalAnswer card={card} />}
    {'knowledge' in card && <details className="space-y-3">
      <summary className="w-fit cursor-pointer text-sm font-medium text-slate-600">知识点、方法与依据</summary>
      <div className="grid gap-4 sm:grid-cols-2"><div><h3 className="text-sm font-semibold">知识点</h3><ul className="mt-2 space-y-2">{card.knowledge.map((entry) => <li key={entry.stable_id} className="text-sm">{entry.name} · {roles[entry.role]}<p className="text-xs text-slate-500">{entry.stable_id} · {scopeLabel(entry.course_scope)}</p><Evidence refs={entry.evidence_refs} /></li>)}</ul></div><div><h3 className="text-sm font-semibold">方法</h3><ul className="mt-2 space-y-2">{card.methods.map((entry) => <li key={entry.stable_id} className="text-sm">{entry.name}<p className="text-xs text-slate-500">{entry.stable_id} · {scopeLabel(entry.course_scope)}</p><Evidence refs={entry.evidence_refs} /></li>)}</ul></div></div>
      <TextList title="未匹配概念" items={card.unmapped_concepts.map((entry) => `${entry.name}（${entry.evidence_refs.join('、')}）`)} />
      <div><h3 className="text-sm font-semibold">课程适用范围</h3><p className="mt-1 text-sm">{card.course_scope.uncertain ? '待确定' : card.assessment_scope ? metadataScopeLabels[card.assessment_scope] : card.course_scope.applicable.map(scopeLabel).join('、') || '未确认'}</p></div>
    </details>}
    <TextList title="仍需人工确认" items={card.uncertainties} />
    <div className="rounded-lg bg-indigo-50/60 p-3"><h3 className="text-xs font-semibold text-indigo-800">检索摘要</h3><QuestionContent text={card.retrieval_summary} className="mt-1 text-sm" /></div>
  </div>
}
