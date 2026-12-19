'use client'

import { isAxiosError } from 'axios'
import Link from 'next/link'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { FloatingBatchBar } from '@/components/FloatingBatchBar'
import { getQuestionProcessing, requestQuestionProcessing, type QuestionDto, type QuestionProcessingDto } from '@/lib/api'
import { usePolling } from '@/lib/hooks/usePolling'
import { supportsAiSolution } from '@/lib/subjects'
import { toErrorView } from '@/lib/view-models/errors'

type Target = Pick<QuestionDto, 'id' | 'question_number' | 'version'>
type Progress = { phase: 'submitting' | 'tracking' | 'finished' | 'error'; message: string; runId?: string }
type Row = Target & Progress

function progress(state: QuestionProcessingDto): Progress {
  const runId = state.run?.id
  switch (state.status) {
    case 'queued': return { phase: 'tracking', runId, message: state.dispatch_pending ? '已排队，等待后台补投' : '已排队' }
    case 'running': return { phase: 'tracking', runId, message: '生成中' }
    case 'ready': return { phase: 'finished', message: state.run?.result?.final_answer?.text?.trim() ? '生成成功' : '任务已结束，未返回答案' }
    case 'needs_review': return { phase: 'finished', message: 'AI 已记录疑点' }
    case 'failed': return { phase: 'error', message: `生成失败：${state.run?.error_message || '请查看详情'}` }
    default: return { phase: 'error', message: '任务已变化，请查看详情' }
  }
}

interface Props {
  questions: QuestionDto[]
  disabled: boolean
  hideAiGeneration?: boolean
  onClearSelection: () => void
  onComplete: () => void
  children: ReactNode
}

function hasAiAnswerOrSolution(question: QuestionDto) {
  const provenance = question.content_provenance
  return Boolean(question.pilot_solution) || provenance?.answer?.source === 'ai_generated'
    || provenance?.solution?.source === 'ai_generated'
}

export function GenerationBatchActions({ questions, disabled, hideAiGeneration = false, onClearSelection, onComplete, children }: Props) {
  const [confirmation, setConfirmation] = useState<Target[]>([])
  const [rows, setRows] = useState<Row[]>([])
  const controller = useRef<AbortController | null>(null)
  const retryKeys = useRef(new Map<string, string>())
  const panel = useRef<HTMLElement>(null)
  const submitting = rows.filter((row) => row.phase === 'submitting').length
  const tracking = rows.filter((row) => row.phase === 'tracking')
  const active = submitting > 0 || tracking.length > 0
  // 英语等暂不支持 AI 解题的学科不参与批量生成；原始答案与解析不计入 AI 内容。
  const supported = questions.filter((question) => supportsAiSolution(question.subject))
  const unsupportedCount = questions.length - supported.length
  const eligible = supported.filter((question) => !hasAiAnswerOrSolution(question))
  const skippedExisting = supported.length - eligible.length
  const showAiAction = !hideAiGeneration && (questions.length === 0 || supported.length > 0)
  const blocked = active || disabled || !showAiAction || !eligible.length
  const selectionChanged = confirmation.length !== eligible.length
    || confirmation.some((q, i) => eligible[i]?.id !== q.id || eligible[i]?.version !== q.version)
  useEffect(() => () => controller.current?.abort(), [])
  const refreshPending = useRef(false)
  useEffect(() => {
    if (!active && !disabled && refreshPending.current) {
      refreshPending.current = false
      onComplete()
    }
  }, [active, disabled, onComplete, rows.length])

  function update(id: string, next: Progress) {
    setRows((current) => current.map((row) => row.id === id ? { ...row, ...next } : row))
  }

  async function submit() {
    if (blocked || !confirmation.length || selectionChanged) return
    controller.current?.abort()
    controller.current = new AbortController()
    const { signal } = controller.current
    refreshPending.current = true
    setConfirmation([])
    setRows(confirmation.map((q) => ({ ...q, phase: 'submitting', message: '等待提交' })))
    window.requestAnimationFrame?.(() => panel.current?.scrollIntoView?.({ block: 'nearest' }))
    for (const { id, version } of confirmation) {
      if (signal.aborted) return
      update(id, { phase: 'submitting', message: '检查生成状态' })
      try {
        const state = await getQuestionProcessing(id, signal)
        if (signal.aborted) return
        if (state.question_id !== id) {
          update(id, { phase: 'error', message: '题目不匹配，未提交' })
        } else if (state.status === 'queued' || state.status === 'running') {
          update(id, progress(state))
        } else if (state.preview_run && ['queued', 'running', 'ready', 'needs_review'].includes(state.preview_run.status)) {
          update(id, { phase: 'finished', message: '已有解答预览，跳过' })
        } else if (state.requires_preview || state.run?.result?.final_answer?.text?.trim() || state.run?.result?.steps?.length) {
          update(id, { phase: 'finished', message: '已生成，跳过' })
        } else if (!Number.isInteger(version) || state.version !== version || !state.input_hash?.trim() || !['pending', 'stale', 'failed', 'ready', 'needs_review'].includes(state.status)) {
          update(id, { phase: 'error', message: '题目版本或输入已变化，请刷新后重试' })
        } else {
          // 响应丢失后再次确认同一输入时，复用请求键，避免重复扣费。
          const input = `${id}:${version}:${state.input_hash}`
          const key = retryKeys.current.get(input) ?? crypto.randomUUID()
          retryKeys.current.set(input, key)
          update(id, { phase: 'submitting', message: '提交中' })
          const result = await requestQuestionProcessing(id, { version, input_hash: state.input_hash, idempotency_key: key }, signal)
          if (signal.aborted) return
          if (result.question_id !== id) {
            update(id, { phase: 'error', message: '返回题目不匹配，请查看详情' })
            continue
          }
          retryKeys.current.delete(input)
          update(id, progress(result))
        }
      } catch (cause) {
        if (!signal.aborted) update(id, { phase: 'error', message: `请求失败：${toErrorView(cause).message}` })
      }
    }
  }

  // 只读跟进已确认的任务。保存教学属性可能递增题目版本，按任务 ID 判断归属。
  usePolling(tracking.length > 0, async () => {
    const signal = controller.current?.signal
    if (!signal || signal.aborted) return
    let ok = true
    for (const { id, runId } of tracking) {
      if (signal.aborted) return
      try {
        const state = await getQuestionProcessing(id, signal)
        if (signal.aborted) return
        if (state.question_id !== id || (runId && state.run?.id !== runId)) {
          update(id, { phase: 'error', message: '任务已变化，请查看详情' })
        } else update(id, progress(state))
      } catch (cause) {
        const status = isAxiosError(cause) ? cause.response?.status : undefined
        if (status && status >= 400 && status < 500 && status !== 408 && status !== 429) {
          if (!signal.aborted) update(id, { phase: 'error', message: `状态读取失败：${toErrorView(cause).message}` })
          continue
        }
        ok = false
        if (!signal.aborted) update(id, { phase: 'tracking', message: `状态读取失败，自动重试：${toErrorView(cause).message}` })
      }
    }
    return ok
  })

  const skipReasons = [
    unsupportedCount ? `${unsupportedCount} 道暂不支持 AI 解答的英语题目` : null,
    skippedExisting ? `${skippedExisting} 道已有 AI 答案或解析的题目` : null,
  ].filter(Boolean).join('、')

  return (
    <>
      <FloatingBatchBar selectedCount={questions.length} itemLabel="道题目" onClearSelection={onClearSelection} disabled={disabled || !!confirmation.length}>
        {showAiAction ? (
          <>
            <button type="button" disabled={blocked} className="rounded-xl bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
              title={!eligible.length ? '所选题目均已有 AI 答案或解析' : undefined}
              onClick={() => setConfirmation(eligible.map(({ id, version, question_number }) => ({ id, version, question_number })))}>
              批量 AI 生成答案与解析
            </button>
            {!!supported.length && !eligible.length && !active && (
              <span className="text-xs text-slate-300">所选题目已有 AI 答案或解析，无需重复生成</span>
            )}
          </>
        ) : null}
        {children}
      </FloatingBatchBar>
      <ConfirmDialog open={confirmation.length > 0} title="确认批量 AI 生成答案与解析"
        description={`本次选择 ${questions.length} 道题目，其中 ${confirmation.length} 道尚无 AI 解答，将只提交这些题目${skipReasons ? `（已跳过 ${skipReasons}）` : ''}。生成结果自动保存，保留原卷和人工编辑。已有 AI 解答或预览的题目自动跳过。可能产生模型和索引费用，提交期间请勿离开题库。`}
        confirmLabel="确认批量生成" confirmDisabled={blocked || selectionChanged} onCancel={() => setConfirmation([])} onConfirm={submit}>
        {selectionChanged && <p role="alert" className="mt-2 text-sm text-amber-800">所选题目已变化，请返回后重新确认。</p>}
      </ConfirmDialog>
      {rows.length > 0 && (
        <section ref={panel} aria-label="批量 AI 生成进度" className="rounded-xl border border-indigo-200 bg-white p-4 text-sm">
          <div className="flex items-center justify-between gap-3">
            <p role="status" className="font-medium">批量 AI 生成 · 已结束 {rows.length - tracking.length - submitting} / {rows.length} 道</p>
            {!active && <button type="button" onClick={() => setRows([])} className="text-slate-600 hover:underline">收起结果</button>}
          </div>
          <ul className="mt-2 max-h-64 divide-y divide-slate-100 overflow-y-auto">
            {rows.map((row) => (
              <li key={row.id} className="flex flex-wrap items-center gap-2 py-2">
                <span>题目 {row.question_number}</span>
                <span className={row.phase === 'error' ? 'text-rose-700' : 'text-slate-600'}>{row.message}</span>
                <Link href={`/questions/${row.id}?solutionView=ai`} target="_blank" rel="noopener" className="ml-auto text-indigo-700 hover:underline">查看详情</Link>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  )
}
