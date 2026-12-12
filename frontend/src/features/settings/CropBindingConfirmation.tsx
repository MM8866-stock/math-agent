'use client'

import { useLayoutEffect, useRef } from 'react'
import { createPortal } from 'react-dom'

import { ConfirmDialog } from '@/components/ConfirmDialog'

interface CropBindingConfirmationProps {
  title: string
  description: string
  confirmLabel: string
  busyLabel?: string
  busy?: boolean
  danger?: boolean
  /** 抽屉原生 dialog 内的确认必须留在同一个 top layer。 */
  insideDrawer?: boolean
  returnFocus?: HTMLElement | null
  returnFocusId?: string
  onCancel: () => void
  onConfirm: () => void | Promise<void>
}

/** 只为本页补齐共享确认框的焦点圈定与返回，不改变旧页的确认行为。 */
export function CropBindingConfirmation({ insideDrawer = false, returnFocus, returnFocusId, ...props }: CropBindingConfirmationProps) {
  const host = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    const previous = returnFocus ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null)
    const dialog = host.current?.querySelector<HTMLElement>('[role="dialog"]')
    if (!dialog) return
    const drawer = dialog.closest('dialog')
    dialog.tabIndex = -1
    const focusable = () => Array.from(dialog.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'))
    const focusFirst = () => (focusable()[0] || dialog).focus()
    focusFirst()
    const containFocus = (event: FocusEvent) => {
      if (event.target instanceof Node && !dialog.contains(event.target)) focusFirst()
    }
    document.addEventListener('focusin', containFocus)
    return () => {
      document.removeEventListener('focusin', containFocus)
      // 等确认框卸载且背景解除 inert 后，再归还焦点。
      queueMicrotask(() => {
        if (dialog.isConnected) return
        if (previous?.isConnected) previous.focus()
        if (document.activeElement === previous) return
        if (drawer?.open) drawer.querySelector<HTMLElement>('button:not(:disabled)')?.focus()
        else if (returnFocusId) document.getElementById(returnFocusId)?.focus({ preventScroll: true })
      })
    }
  }, [returnFocus, returnFocusId])

  const content = <div ref={host} className="[&_button]:focus-visible:outline-2 [&_button]:focus-visible:outline-offset-2 [&_button]:focus-visible:outline-blue-600">
    <ConfirmDialog open {...props} />
  </div>
  return insideDrawer ? content : createPortal(content, document.body)
}
