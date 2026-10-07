// 模块职责：前端可复用界面组件（frontend/src/components/ConfirmDialog.tsx）。
/**
 * 模块职责：通用二次确认弹窗，用于删除、重试等不可逆操作的确认。
 */

'use client'

import { useEffect, useId } from 'react'


interface ConfirmDialogProps {
  open: boolean
  title: string
  description: string
  confirmLabel: string
  busyLabel?: string
  busy?: boolean
  danger?: boolean
  onCancel: () => void
  onConfirm: () => void | Promise<void>
}

/** 渲染通用确认弹窗：支持忙碌态与危险操作配色，Esc 在非忙碌时等同于取消。 */
export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel,
  busyLabel = '提交中',
  busy = false,
  danger = false,
  onCancel,
  onConfirm,
}: ConfirmDialogProps) {
  const titleId = useId()

  // 仅在弹窗打开时监听 Esc 取消；忙碌中不允许关闭，避免中断已提交的请求。
  useEffect(() => {
    if (!open) return
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) onCancel()
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [busy, onCancel, open])

  if (!open) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4">
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl"
      >
        <h2 id={titleId} className="text-lg font-semibold text-slate-950">
          {title}
        </h2>
        <p className="mt-3 text-sm leading-6 text-slate-600">{description}</p>
        <div className="mt-6 flex justify-end gap-3">
          <button
            type="button"
            disabled={busy}
            onClick={onCancel}
            className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            返回
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void onConfirm()}
            className={`rounded-lg px-4 py-2 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-60 ${
              danger ? 'bg-red-600 hover:bg-red-700' : 'bg-slate-950 hover:bg-slate-800'
            }`}
          >
            {busy ? busyLabel : confirmLabel}
          </button>
        </div>
      </section>
    </div>
  )
}
