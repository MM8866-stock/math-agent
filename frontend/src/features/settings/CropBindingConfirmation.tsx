'use client'

import { useEffect, useRef } from 'react'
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
  onCancel: () => void
  onConfirm: () => void | Promise<void>
}

/** 只为本页补齐共享确认框的焦点圈定与返回，不改变旧页的确认行为。 */
export function CropBindingConfirmation({ insideDrawer = false, ...props }: CropBindingConfirmationProps) {
  const host = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const dialog = host.current?.querySelector<HTMLElement>('[role="dialog"]')
    if (!dialog) return
    dialog.tabIndex = -1
    const focusable = () => Array.from(dialog.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'))
    const focusFirst = () => (focusable()[0] || dialog).focus()
    focusFirst()
    const trap = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') return
      const items = focusable()
      const first = items[0]
      const last = items[items.length - 1]
      if (!first) { event.preventDefault(); dialog.focus(); return }
      if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog)) {
        event.preventDefault(); last.focus()
      } else if (!event.shiftKey && (document.activeElement === last || document.activeElement === dialog)) {
        event.preventDefault(); first.focus()
      }
    }
    const containFocus = (event: FocusEvent) => {
      if (event.target instanceof Node && !dialog.contains(event.target)) focusFirst()
    }
    document.addEventListener('keydown', trap, true)
    document.addEventListener('focusin', containFocus)
    return () => {
      document.removeEventListener('keydown', trap, true)
      document.removeEventListener('focusin', containFocus)
      if (previous?.isConnected) previous.focus()
    }
  }, [])

  const content = <div ref={host} className="[&_button]:focus-visible:outline-2 [&_button]:focus-visible:outline-offset-2 [&_button]:focus-visible:outline-blue-600">
    <ConfirmDialog open {...props} />
  </div>
  return insideDrawer ? content : createPortal(content, document.body)
}
