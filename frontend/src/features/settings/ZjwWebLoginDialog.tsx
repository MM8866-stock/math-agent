'use client'

import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type ClipboardEvent,
  type KeyboardEvent,
  type PointerEvent,
  type WheelEvent,
} from 'react'

import {
  fetchZjwLoginFrame,
  sendZjwLoginInput,
  type ZjwLoginInputEvent,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

const VIEWPORT_WIDTH = 1024
const VIEWPORT_HEIGHT = 700
const MOVE_BATCH_MS = 35
const ALLOWED_SPECIAL_KEYS = new Set([
  'Enter',
  'Backspace',
  'Delete',
  'Tab',
  'ArrowUp',
  'ArrowDown',
  'ArrowLeft',
  'ArrowRight',
  'Home',
  'End',
  'PageUp',
  'PageDown',
])

interface ZjwWebLoginDialogProps {
  open: boolean
  reason?: string | null
  onCancel: () => Promise<void>
}

function waitMs(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    if (signal.aborted) {
      resolve()
      return
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      window.clearTimeout(timer)
      resolve()
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

function isAbortError(cause: unknown): boolean {
  if (!cause || typeof cause !== 'object') return false
  const candidate = cause as { name?: string; code?: string }
  return candidate.name === 'AbortError' || candidate.name === 'CanceledError' || candidate.code === 'ERR_CANCELED'
}

function toViewportCoords(element: HTMLElement, clientX: number, clientY: number) {
  const rect = element.getBoundingClientRect()
  const rawX = rect.width > 0 ? ((clientX - rect.left) / rect.width) * VIEWPORT_WIDTH : clientX
  const rawY = rect.height > 0 ? ((clientY - rect.top) / rect.height) * VIEWPORT_HEIGHT : clientY
  return {
    x: Math.max(0, Math.min(VIEWPORT_WIDTH, Math.round(rawX))),
    y: Math.max(0, Math.min(VIEWPORT_HEIGHT, Math.round(rawY))),
  }
}

function mapPointerButton(button: number): 'left' | 'middle' | 'right' {
  if (button === 1) return 'middle'
  if (button === 2) return 'right'
  return 'left'
}

/** 在当前网页内嵌渲染远端受控浏览器画面，并将扫码/验证交互实时转发给后端。 */
export function ZjwWebLoginDialog({ open, reason, onCancel }: ZjwWebLoginDialogProps) {
  if (!open) return null
  return <ZjwWebLoginModalContent reason={reason} onCancel={onCancel} />
}

function ZjwWebLoginModalContent({
  reason,
  onCancel,
}: {
  reason?: string | null
  onCancel: () => Promise<void>
}) {
  const titleId = useId()
  const stageRef = useRef<HTMLDivElement>(null)
  const objectUrlRef = useRef<string | null>(null)
  const seqRef = useRef(0)
  const pointerDownRef = useRef(false)
  const pendingMoveRef = useRef<{ x: number; y: number } | null>(null)
  const moveTimerRef = useRef<number | null>(null)
  const sendChainRef = useRef<Promise<void>>(Promise.resolve())
  const disposedRef = useRef(false)

  const [frameUrl, setFrameUrl] = useState<string | null>(null)
  const [streamError, setStreamError] = useState<string | null>(null)
  const [cancelling, setCancelling] = useState(false)

  const revokeCurrentFrame = useCallback(() => {
    if (objectUrlRef.current && typeof URL.revokeObjectURL === 'function') {
      URL.revokeObjectURL(objectUrlRef.current)
      objectUrlRef.current = null
    }
  }, [])

  const enqueueEvents = useCallback((events: ZjwLoginInputEvent[]) => {
    if (disposedRef.current || events.length === 0) return
    sendChainRef.current = sendChainRef.current
      .then(async () => {
        if (disposedRef.current) return
        await sendZjwLoginInput(events)
      })
      .catch(() => {
        // 登录完成关闭或瞬时抖动时不打断画布操作。
      })
  }, [])

  const flushPendingMove = useCallback(() => {
    if (moveTimerRef.current !== null) {
      window.clearTimeout(moveTimerRef.current)
      moveTimerRef.current = null
    }
    const move = pendingMoveRef.current
    if (!move) return
    pendingMoveRef.current = null
    enqueueEvents([{ type: 'mouse_move', x: move.x, y: move.y }])
  }, [enqueueEvents])

  const enqueueAfterFlush = useCallback(
    (event: ZjwLoginInputEvent) => {
      if (moveTimerRef.current !== null) {
        window.clearTimeout(moveTimerRef.current)
        moveTimerRef.current = null
      }
      const batch: ZjwLoginInputEvent[] = []
      if (pendingMoveRef.current) {
        batch.push({ type: 'mouse_move', x: pendingMoveRef.current.x, y: pendingMoveRef.current.y })
        pendingMoveRef.current = null
      }
      batch.push(event)
      enqueueEvents(batch)
    },
    [enqueueEvents],
  )

  useEffect(() => {
    disposedRef.current = false
    const controller = new AbortController()
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    stageRef.current?.focus()

    const loop = async () => {
      while (!controller.signal.aborted && !disposedRef.current) {
        const startedAt = Date.now()
        try {
          const result = await fetchZjwLoginFrame(seqRef.current, controller.signal)
          if (controller.signal.aborted || disposedRef.current) break
          setStreamError(null)
          seqRef.current = Math.max(seqRef.current, result.seq)
          if (result.status === 'frame' && result.blob) {
            if (typeof URL.createObjectURL === 'function') {
              const nextUrl = URL.createObjectURL(result.blob)
              revokeCurrentFrame()
              objectUrlRef.current = nextUrl
              setFrameUrl(nextUrl)
            }
          } else if (result.status === 'ended') {
            break
          } else if (result.status === 'unchanged') {
            const elapsed = Date.now() - startedAt
            if (elapsed < 100) {
              await waitMs(100 - elapsed, controller.signal)
            }
          }
        } catch (cause) {
          if (controller.signal.aborted || disposedRef.current || isAbortError(cause)) break
          setStreamError(`登录画面同步暂时中断，正在重连。${toErrorView(cause).message}`)
          await waitMs(350, controller.signal)
        }
      }
    }

    void loop()
    return () => {
      disposedRef.current = true
      controller.abort()
      if (moveTimerRef.current !== null) {
        window.clearTimeout(moveTimerRef.current)
        moveTimerRef.current = null
      }
      revokeCurrentFrame()
      if (previousFocus && previousFocus.isConnected) {
        previousFocus.focus()
      }
    }
  }, [revokeCurrentFrame])

  const handleCloseCancel = useCallback(async () => {
    if (cancelling) return
    setCancelling(true)
    try {
      await onCancel()
    } finally {
      setCancelling(false)
    }
  }, [cancelling, onCancel])

  useEffect(() => {
    const onWindowKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        void handleCloseCancel()
      }
    }
    window.addEventListener('keydown', onWindowKeyDown, true)
    return () => window.removeEventListener('keydown', onWindowKeyDown, true)
  }, [handleCloseCancel])

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>) => {
    const stage = stageRef.current
    if (!stage || cancelling) return
    stage.focus()
    if (typeof stage.setPointerCapture === 'function') {
      try {
        stage.setPointerCapture(event.pointerId)
      } catch {
        // 测试环境中无真实指针捕获时安全跳过。
      }
    }
    pointerDownRef.current = true
    const { x, y } = toViewportCoords(stage, event.clientX, event.clientY)
    enqueueAfterFlush({
      type: 'mouse_down',
      x,
      y,
      button: mapPointerButton(event.button),
    })
  }

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const stage = stageRef.current
    if (!stage || cancelling || !pointerDownRef.current) return
    pendingMoveRef.current = toViewportCoords(stage, event.clientX, event.clientY)
    if (moveTimerRef.current === null) {
      moveTimerRef.current = window.setTimeout(() => {
        flushPendingMove()
      }, MOVE_BATCH_MS)
    }
  }

  const handlePointerEnd = (event: PointerEvent<HTMLDivElement>) => {
    const stage = stageRef.current
    if (!stage || !pointerDownRef.current) return
    pointerDownRef.current = false
    if (typeof stage.releasePointerCapture === 'function') {
      try {
        stage.releasePointerCapture(event.pointerId)
      } catch {
        // 忽略未捕获的指针释放异常。
      }
    }
    const { x, y } = toViewportCoords(stage, event.clientX, event.clientY)
    enqueueAfterFlush({
      type: 'mouse_up',
      x,
      y,
      button: mapPointerButton(event.button),
    })
  }

  const handleWheel = (event: WheelEvent<HTMLDivElement>) => {
    const stage = stageRef.current
    if (!stage || cancelling) return
    const { x, y } = toViewportCoords(stage, event.clientX, event.clientY)
    const dx = Number.isFinite(event.deltaX) ? Math.max(-2000, Math.min(2000, event.deltaX)) : 0
    const dy = Number.isFinite(event.deltaY) ? Math.max(-2000, Math.min(2000, event.deltaY)) : 0
    if (dx === 0 && dy === 0) return
    enqueueAfterFlush({ type: 'wheel', x, y, delta_x: dx, delta_y: dy })
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (cancelling || event.nativeEvent.isComposing) return
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a') {
      event.preventDefault()
      enqueueAfterFlush({ type: 'select_all' })
      return
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'v') {
      return
    }
    if (ALLOWED_SPECIAL_KEYS.has(event.key)) {
      event.preventDefault()
      enqueueAfterFlush({ type: 'key_press', key: event.key })
      return
    }
    if (!event.ctrlKey && !event.metaKey && !event.altKey && event.key.length === 1) {
      event.preventDefault()
      enqueueAfterFlush({ type: 'insert_text', text: event.key })
    }
  }

  const handlePaste = (event: ClipboardEvent<HTMLDivElement>) => {
    if (cancelling) return
    const raw = event.clipboardData?.getData('text') ?? ''
    const cleaned = raw.replace(/[\x00-\x1f\x7f]/g, '')
    if (!cleaned) return
    event.preventDefault()
    for (let offset = 0; offset < cleaned.length; offset += 200) {
      enqueueAfterFlush({ type: 'insert_text', text: cleaned.slice(offset, offset + 200) })
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4"
    >
      <div className="flex w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-3">
          <div>
            <h3 id={titleId} className="text-base font-semibold text-slate-950">
              组卷网网页登录
            </h3>
            <p className="text-xs text-slate-600">
              {reason || '请在下方实时画面中完成扫码、短信或人工滑动验证，登录成功后将自动保存并关闭弹窗。'}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={cancelling}
              onClick={() => enqueueAfterFlush({ type: 'reload' })}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
            >
              刷新登录页
            </button>
            <button
              type="button"
              disabled={cancelling}
              onClick={() => void handleCloseCancel()}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
            >
              {cancelling ? '正在关闭…' : '取消并关闭'}
            </button>
          </div>
        </div>

        {streamError ? (
          <p role="alert" className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-900">
            {streamError}
          </p>
        ) : null}

        <div className="bg-slate-100 p-3">
          <div
            ref={stageRef}
            tabIndex={0}
            role="application"
            aria-label="组卷网实时登录画面"
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerEnd}
            onPointerCancel={handlePointerEnd}
            onWheel={handleWheel}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            className="relative mx-auto aspect-[1024/700] w-full max-w-[1024px] touch-none select-none overflow-hidden rounded-lg border border-slate-300 bg-white outline-none focus-visible:ring-2 focus-visible:ring-slate-900"
          >
            {frameUrl ? (
              // 使用受控 blob 对象 URL 绘制单帧登录截图，随下一帧或销毁立即释放。
              // eslint-disable-next-line @next/next/no-img-element
              <img
                src={frameUrl}
                alt="组卷网实时登录画面"
                draggable={false}
                className="h-full w-full select-none object-contain"
              />
            ) : (
              <div className="flex h-full w-full items-center justify-center p-6 text-sm text-slate-600">
                正在连接组卷网登录页面并加载实时画面…
              </div>
            )}
          </div>
        </div>

        <div className="border-t border-slate-200 bg-slate-50 px-4 py-2 text-xs text-slate-600">
          提示：点击画面任意位置即可扫码、输入账号密码或拖拽滑块；支持直接键盘输入与粘贴。
        </div>
      </div>
    </div>
  )
}
