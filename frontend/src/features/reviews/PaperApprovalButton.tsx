'use client'

import { useEffect, useRef, useState } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { approveReviewPaper, type PaperApprovalDto, type PaperApprovalResultDto } from '@/lib/api/paper-reviews'
import { PaperReviewProblem, paperReviewError } from './paperReviewErrors'
import { preparePaperApproval } from './paperReviewModel'

type Check = { status: 'loading' } | { status: 'blocked'; message: string } | { status: 'ready'; payload: PaperApprovalDto }

interface Props {
  paperId: string
  title: string
  disabled?: boolean
  onBusy: (busy: boolean) => void
  onCompleted: (result: PaperApprovalResultDto) => void
  onUncertain: () => void
}

export function PaperApprovalButton({ paperId, title, disabled, onBusy, onCompleted, onUncertain }: Props) {
  const [check, setCheck] = useState<Check | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const sending = useRef(false)

  useEffect(() => () => controller.current?.abort(), [])

  const close = () => {
    if (sending.current) return
    controller.current?.abort()
    setCheck(null)
    onBusy(false)
  }
  const begin = async () => {
    if (sending.current || check || disabled) return
    controller.current?.abort()
    const active = new AbortController()
    controller.current = active
    setCheck({ status: 'loading' })
    onBusy(true)
    try {
      const payload = await preparePaperApproval(paperId, active.signal)
      if (!active.signal.aborted) setCheck({ status: 'ready', payload })
    } catch (cause) {
      if (!active.signal.aborted) setCheck({ status: 'blocked', message: paperReviewError(cause) })
    }
  }
  const submit = async () => {
    if (sending.current || check?.status !== 'ready') return
    const payload = check.payload
    sending.current = true
    setSubmitting(true)
    try {
      const result = await approveReviewPaper(paperId, payload)
      if (!Number.isInteger(result.approved) || !Number.isInteger(result.regeneration_queued) ||
          result.approved !== payload.items.length || result.regeneration_queued !== payload.rejected_items.length) {
        throw new PaperReviewProblem('服务端返回的处理数量与确认快照不一致。')
      }
      if (typeof result.paper_registered !== 'boolean') {
        throw new PaperReviewProblem('服务端未明确返回试卷登记结果，不能确认是否入库。')
      }
      if (!controller.current?.signal.aborted) {
        setCheck(null)
        onCompleted(result)
      }
    } catch (cause) {
      if (!controller.current?.signal.aborted) {
        setCheck({ status: 'blocked', message: `提交结果未确认，不会自动重试。${paperReviewError(cause)} 请关闭提示并刷新本卷状态。` })
        onUncertain()
      }
    } finally {
      sending.current = false
      setSubmitting(false)
      onBusy(false)
    }
  }

  const registrationOnly = check?.status === 'ready' && !check.payload.items.length && !check.payload.rejected_items.length

  return <>
    <button type="button" disabled={disabled || Boolean(check)} onClick={() => void begin()} className="rounded-xl bg-emerald-700 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-800 disabled:opacity-50">通过试卷</button>
    {check && check.status !== 'ready' ? <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4">
      <section role="dialog" aria-modal="true" aria-labelledby="paper-check-title" className="w-full max-w-lg rounded-2xl bg-white p-6 shadow-xl">
        <h2 id="paper-check-title" className="font-semibold">核对《{title}》</h2>
        <p role={check.status === 'blocked' ? 'alert' : 'status'} className="my-4 text-sm leading-6">{check.status === 'loading' ? '正在读取本卷全部分页并核对每道待审题的版本和材料…' : check.message}</p>
        <button type="button" onClick={close} className="rounded-lg border border-slate-300 px-4 py-2 text-sm">{check.status === 'loading' ? '取消核对' : '关闭'}</button>
      </section>
    </div> : null}
    <ConfirmDialog open={check?.status === 'ready'} title={registrationOnly ? `登记《${title}》到试卷库？` : `通过《${title}》并处理拒绝题？`}
      description={registrationOnly ? '本卷已无待审或待重生成题目，将登记到试卷库，不重复批准已通过题目。登记结果以服务端确认后为准。' : check?.status === 'ready' ? `将通过 ${check.payload.items.length} 道题，并按已保存的修改建议重生成 ${check.payload.rejected_items.length} 道拒绝题。其他已通过题不变；生成结果仍需人工复审。` : ''}
      confirmLabel={registrationOnly ? '确认登记试卷库' : '确认通过并处理拒绝题'} busy={submitting} onCancel={close} onConfirm={submit} />
  </>
}
