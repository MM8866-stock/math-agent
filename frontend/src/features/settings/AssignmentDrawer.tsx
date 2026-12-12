'use client'

import { useEffect, useId, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { CropBindingConfirmation } from './CropBindingConfirmation'
import { cropSecondaryClass } from './cropModelSettings'
import styles from './CropModelSettings.module.css'

export function AssignmentDrawer({ title, children, onClose, busy = false, confirmation, dirty = false, returnFocusId, wide = false }: {
  title: string
  children: ReactNode
  onClose: () => void
  busy?: boolean
  dirty?: boolean
  confirmation?: ReactNode
  wide?: boolean
  returnFocusId?: string
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const titleId = useId()

  useEffect(() => {
    const element = dialog.current
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const overflow = document.body.style.overflow
    element?.showModal()
    document.body.style.overflow = 'hidden'
    return () => {
      element?.close()
      document.body.style.overflow = overflow
      if (previous?.isConnected) previous.focus()
      if (document.activeElement !== previous && returnFocusId) {
        document.getElementById(returnFocusId)?.focus({ preventScroll: true })
      }
    }
  }, [returnFocusId])

  useEffect(() => {
    if (!dirty && !busy) return
    const protect = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [busy, dirty])

  return createPortal(
    <dialog
      ref={dialog}
      aria-labelledby={titleId}
      aria-modal="true"
      className={`${styles.drawer} fixed inset-y-0 left-auto right-0 m-0 h-dvh max-h-dvh w-full ${wide ? 'max-w-3xl' : 'max-w-lg'} border-0 bg-white p-0 text-slate-950 shadow-2xl backdrop:bg-slate-950/35`}
      onCancel={(event) => {
        event.preventDefault()
        if (!busy && !confirmation) onClose()
      }}
      onClick={(event) => {
        if (busy || confirmation || event.target !== event.currentTarget) return
        const { left, right, top, bottom } = event.currentTarget.getBoundingClientRect()
        if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) onClose()
      }}
    >
      <div inert={Boolean(confirmation)} aria-hidden={confirmation ? true : undefined}>
        <header className="sticky top-0 z-10 flex items-center justify-between gap-4 border-b border-slate-200 bg-white px-5 py-4">
          <h2 id={titleId} className="text-lg font-semibold">{title}</h2>
          <button type="button" className={cropSecondaryClass} disabled={busy} onClick={onClose}>关闭</button>
        </header>
        <div className="space-y-4 p-5">{children}</div>
      </div>
      {confirmation}
    </dialog>,
    document.body,
  )
}

export function DiscardAssignment({ onCancel, onConfirm }: { onCancel: () => void; onConfirm: () => void }) {
  return <CropBindingConfirmation
    insideDrawer
    title="放弃未保存的修改？"
    description="关闭抽屉会丢弃此处未保存的输入。"
    confirmLabel="放弃修改并关闭"
    danger
    onCancel={onCancel}
    onConfirm={onConfirm}
  />
}
