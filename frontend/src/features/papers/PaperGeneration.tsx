'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { QuestionContent } from '@/components/QuestionContent'
import { QuestionMetadataPanel } from '@/features/questions/QuestionMetadataPanel'
import { QuestionProcessingPanel } from '@/features/questions/QuestionProcessingPanel'
import { getQuestion, type QuestionDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import type { ReaderRow } from './PaperReaderTypes'

interface Props {
  row: ReaderRow
  kind: 'solution' | 'metadata'
  onClose: (changed: boolean) => void
}

export function PaperGeneration({ row, kind, onClose }: Props) {
  const title = kind === 'solution' ? '生成答案与解析' : '生成难度与知识点'
  const dialog = useRef<HTMLDialogElement>(null)
  const [question, setQuestion] = useState<QuestionDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [actions, setActions] = useState<HTMLDivElement | null>(null)
  const [active, setActive] = useState(false)
  const [deciding, setDeciding] = useState(false)
  const [confirmClose, setConfirmClose] = useState(false)
  const changed = useRef(false)
  const id = row.question_id

  useEffect(() => {
    const element = dialog.current
    if (!element) return
    element.showModal()
    let disposed = false
    void getQuestion(id).then(data => {
      if (disposed) return
      if (data.id !== id) throw new Error('题目不匹配，请刷新试卷')
      setQuestion(data)
      changed.current = !!row.pilot_solution && row.pilot_solution.version !== data.version
    }).catch(cause => {
      if (!disposed) setError(toErrorView(cause).message)
    })
    return () => { disposed = true; element.close() }
  }, [id, row.pilot_solution])

  const refresh = useCallback(async () => {
    changed.current = true
    const latest = await getQuestion(id)
    if (latest.id !== id) throw new Error('题目不匹配，请刷新试卷')
    setQuestion(latest)
  }, [id])
  const activity = useCallback((running: boolean) => {
    if (running) changed.current = true
    setActive(running)
  }, [])
  const close = () => {
    if (deciding) return
    if (active) setConfirmClose(true)
    else onClose(changed.current)
  }

  return <dialog ref={dialog} aria-label={title} onCancel={event => { event.preventDefault(); close() }}
    className="m-auto max-h-[92dvh] w-[min(94vw,48rem)] rounded-2xl bg-white p-4 text-slate-900 shadow-xl backdrop:bg-slate-950/30 sm:p-6">
    <div className="mb-4 flex items-center justify-between gap-2">
      <h2 className="font-semibold">{title}</h2>
      <button type="button" onClick={close} disabled={deciding} aria-label="关闭生成窗口" className="rounded-lg border px-3 py-2 text-sm disabled:opacity-50">
        {active && !deciding ? '后台继续并关闭' : '关闭'}
      </button>
    </div>
    <QuestionContent className="rounded-lg bg-slate-50 p-3 text-sm"
      text={`第 ${row.question_no || row.source_order} 题 · ${question?.stem_text ?? row.stem_text}`} />
    {row.pilot_solution && <p className="mt-3 text-sm text-teal-800">
      {kind === 'solution' ? '本题有历史试评。新解答保存后才会在卷内显示。' : '本题有历史试评。分析完成后可回到卷内查看新结果。'}
    </p>}
    {error ? <p role="alert" className="mt-3 text-rose-700">{error}</p> : !question ? <p role="status">正在读取题目版本…</p> : kind === 'solution' ? (
      <QuestionProcessingPanel question={question} onQuestionChanged={refresh} onActiveChange={activity} onDecidingChange={setDeciding} />
    ) : (
      <div className="mt-4 space-y-3">
        <div ref={setActions} className="space-y-2 text-sm" />
        <QuestionMetadataPanel initialScope={row.pilot_solution?.version === question.version ? row.pilot_solution.assessment_scope : undefined} question={question} onQuestionChanged={refresh} actions={actions} onActiveChange={activity} />
      </div>
    )}
    <ConfirmDialog open={confirmClose && active && !deciding} title="生成任务仍在进行" description="关闭后任务会继续在后台进行，稍后可重新打开查看状态。"
      confirmLabel="关闭窗口，任务继续" onCancel={() => setConfirmClose(false)} onConfirm={() => onClose(true)} />
  </dialog>
}
