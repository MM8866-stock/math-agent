'use client'

import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react'

export function SettingsHint({ label, children }: { label: string; children: ReactNode }) {
  const tooltipId = useId()
  const trigger = useRef<HTMLButtonElement>(null)
  const hovered = useRef(false)
  const [position, setPosition] = useState<{ left: number; top?: number; bottom?: number; width: number; maxHeight: number } | null>(null)
  const open = position !== null

  const locate = useCallback(() => {
    const rect = trigger.current?.getBoundingClientRect()
    if (!rect) return null
    const width = Math.min(320, window.innerWidth - 32)
    const below = window.innerHeight - rect.bottom
    const above = rect.top
    return {
      left: Math.max(16, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - 16)),
      width,
      maxHeight: Math.max(0, Math.max(below, above) - 16),
      ...(below >= above ? { top: rect.bottom } : { bottom: window.innerHeight - rect.top }),
    }
  }, [])

  useEffect(() => {
    if (!open) return
    const reposition = () => setPosition(locate())
    window.addEventListener('resize', reposition)
    window.addEventListener('scroll', reposition, true)
    return () => {
      window.removeEventListener('resize', reposition)
      window.removeEventListener('scroll', reposition, true)
    }
  }, [locate, open])

  return <span
    className="inline-flex shrink-0 align-middle"
    onMouseEnter={() => { hovered.current = true; setPosition(locate()) }}
    onMouseLeave={() => { hovered.current = false; if (document.activeElement !== trigger.current) setPosition(null) }}
  >
    <button
      ref={trigger}
      type="button"
      aria-label={label}
      aria-describedby={tooltipId}
      onFocus={() => setPosition(locate())}
      onBlur={() => { if (!hovered.current) setPosition(null) }}
      onKeyDown={(event) => { if (event.key === 'Escape' && open) { event.preventDefault(); event.stopPropagation(); setPosition(null) } }}
      className="inline-flex h-5 w-5 items-center justify-center rounded-full text-xs font-medium text-slate-400 hover:bg-slate-100 hover:text-slate-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-500"
    >
      <span aria-hidden="true" className="inline-flex h-3.5 w-3.5 items-center justify-center rounded-full border border-current text-[10px]">?</span>
    </button>
    <span
      id={tooltipId}
      role="tooltip"
      hidden={!open}
      style={position ?? undefined}
      className="fixed z-[60] py-2 text-left text-xs font-normal leading-5 text-slate-100"
    >
      <span className="block max-h-[inherit] overflow-y-auto rounded-lg bg-slate-900 px-3 py-2 whitespace-normal break-words shadow-lg">{children}</span>
    </span>
  </span>
}
