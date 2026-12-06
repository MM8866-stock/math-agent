// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/RegionPageCanvas.tsx）。
/**
 * 模块职责：原页画布，负责题框的绘制、拖拽、缩放与键盘微调。
 */

'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import type { CSSProperties, KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent } from 'react'
import { getImportPagePreview, type RegionBlockDto } from '@/lib/api'
import {
  asPageRect, drawRect, HANDLES, moveRect, nudgeRect, pointInPage, resizeRect,
  type Handle, type PagePoint, type PageRect,
} from './regionCanvasGeometry'
import { useRegionAsset, type RegionAssetStatus } from './useRegionAsset'

/** 画布上的一块可交互题框：页内唯一 id、几何矩形与显示状态。 */
export interface CanvasBox {
  /** `${questionKey}:${partId}`，页内唯一。 */
  id: string
  questionKey: string
  partId: string
  rect: number[]
  label: string
  color: string
  error: boolean
  /** 共享材料副本等不能在画布上直接改。 */
  editable: boolean
  /** 属于当前选中题目（非选中片段）。 */
  related: boolean
}

type Drag =
  | { kind: 'move' | 'resize'; box: CanvasBox; handle: Handle | null; origin: PagePoint; start: PageRect; current: PageRect }
  | { kind: 'draw'; origin: PagePoint; current: PageRect | null }

const HANDLE_POSITION: Record<Handle, CSSProperties> = {
  nw: { left: 0, top: 0, cursor: 'nwse-resize' }, n: { left: '50%', top: 0, cursor: 'ns-resize' },
  ne: { left: '100%', top: 0, cursor: 'nesw-resize' }, e: { left: '100%', top: '50%', cursor: 'ew-resize' },
  se: { left: '100%', top: '100%', cursor: 'nwse-resize' }, s: { left: '50%', top: '100%', cursor: 'ns-resize' },
  sw: { left: 0, top: '100%', cursor: 'nesw-resize' }, w: { left: 0, top: '50%', cursor: 'ew-resize' },
}

/**
 * 原页 + 可拖拽题框。只产生几何意图（onCommit / onDraw / onDelete），
 * 草稿修改、理由和保存都由上层完成；原页未成功解码前不显示任何框。
 */
export function RegionPageCanvas({
  jobId, page, declaredAspect, boxes, blocks, selectedId, readOnly, canDraw, fit,
  onSelect, onCommit, onDraw, onDelete, onStatus,
}: {
  jobId: string
  page: number
  declaredAspect: number
  boxes: CanvasBox[]
  /** 非空时叠加原始块虚线框，仅作参照。 */
  blocks: RegionBlockDto[]
  selectedId: string
  readOnly: boolean
  canDraw: boolean
  fit: 'height' | 'width'
  onSelect: (box: CanvasBox | null) => void
  onCommit: (box: CanvasBox, rect: PageRect) => void
  onDraw: (rect: PageRect) => void
  onDelete: (box: CanvasBox) => void
  onStatus: (key: string, status: RegionAssetStatus) => void
}) {
  const load = useCallback((signal: AbortSignal) => getImportPagePreview(jobId, page, signal), [jobId, page])
  const asset = useRegionAsset(`${jobId}:page:${page}`, load)
  const [decoded, setDecoded] = useState('')
  const [aspect, setAspect] = useState(declaredAspect)
  const [drag, setDrag] = useState<Drag | null>(null)
  const surface = useRef<HTMLDivElement>(null)
  const status: RegionAssetStatus = asset.error ? 'error' : asset.url && decoded === asset.url ? 'ready' : 'loading'
  useEffect(() => { onStatus(`page:${page}`, status) }, [onStatus, page, status])
  const selected = boxes.find((box) => box.id === selectedId)

  const point = (event: ReactPointerEvent): PagePoint | null => {
    const node = surface.current
    return node ? pointInPage(event.clientX, event.clientY, node.getBoundingClientRect()) : null
  }
  const capture = (event: ReactPointerEvent) => {
    try { surface.current?.setPointerCapture?.(event.pointerId) } catch { /* 部分环境不支持捕获，拖拽仍可用 */ }
  }
  const startBox = (event: ReactPointerEvent, box: CanvasBox, handle: Handle | null) => {
    if (event.button !== 0) return
    event.stopPropagation()
    onSelect(box)
    const origin = point(event)
    const start = asPageRect(box.rect)
    if (readOnly || !box.editable || !origin || !start) return
    event.preventDefault()
    capture(event)
    setDrag({ kind: handle ? 'resize' : 'move', box, handle, origin, start, current: start })
  }
  const startSurface = (event: ReactPointerEvent) => {
    if (event.button !== 0 || status !== 'ready') return
    const origin = point(event)
    if (!origin) return
    if (readOnly || !canDraw) { onSelect(null); return }
    event.preventDefault()
    capture(event)
    setDrag({ kind: 'draw', origin, current: null })
  }
  const moveDrag = (event: ReactPointerEvent) => {
    if (!drag) return
    const at = point(event)
    if (!at) return
    if (drag.kind === 'draw') { setDrag({ ...drag, current: drawRect(drag.origin, at) }); return }
    const dx = at[0] - drag.origin[0]
    const dy = at[1] - drag.origin[1]
    const current = drag.kind === 'move' ? moveRect(drag.start, dx, dy) : resizeRect(drag.start, drag.handle ?? 'se', dx, dy)
    setDrag({ ...drag, current })
  }
  const endDrag = (commit: boolean) => {
    const finished = drag
    setDrag(null)
    if (!finished || !commit) return
    if (finished.kind === 'draw') {
      if (finished.current) onDraw(finished.current)
      else onSelect(null)
      return
    }
    const changed = finished.current.some((value, index) => {
      const start = finished.start[index]
      return start !== undefined && Math.abs(value - start) >= 0.01
    })
    if (changed) onCommit(finished.box, finished.current)
  }
  const keyDown = (event: ReactKeyboardEvent) => {
    if (event.key === 'Escape') { onSelect(null); return }
    if (!selected || readOnly || !selected.editable) return
    if (event.key === 'Delete' || event.key === 'Backspace') {
      event.preventDefault()
      onDelete(selected)
      return
    }
    const rect = asPageRect(selected.rect)
    const next = rect ? nudgeRect(rect, event.key, event.shiftKey) : null
    if (next) {
      event.preventDefault()
      onCommit(selected, next)
    }
  }

  const sizing: CSSProperties = fit === 'height'
    ? { aspectRatio: String(aspect), width: `min(100%, calc((100vh - 240px) * ${aspect}))` }
    : { aspectRatio: String(aspect), width: '100%' }
  return <div className="flex justify-center">
    <div ref={surface} role="application" aria-label={`第 ${page} 页原页裁剪画布`} tabIndex={0} onKeyDown={keyDown}
      onPointerDown={startSurface} onPointerMove={moveDrag} onPointerUp={() => endDrag(true)} onPointerCancel={() => endDrag(false)}
      className={`relative select-none overflow-hidden border border-slate-300 bg-slate-50 shadow-sm outline-none focus-visible:ring-2 focus-visible:ring-blue-500 ${canDraw && !readOnly ? 'cursor-crosshair' : ''}`}
      style={{ ...sizing, touchAction: 'none' }}>
      {asset.error ? <div role="alert" className="absolute inset-0 flex flex-col items-center justify-center gap-2 p-4 text-center text-sm text-red-700">
        <p>第 {page} 页原页加载失败：{asset.error}</p>
        <button type="button" onPointerDown={(event) => event.stopPropagation()} onClick={asset.retry} className="rounded border border-red-300 bg-white px-3 py-1">重试原页</button>
      </div> : asset.url ? <>
        {/* 已认证 blob URL，不能交给 next/image 做优化。 */}
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={asset.url} alt={`第 ${page} 页原页`} className="pointer-events-none absolute inset-0 size-full object-fill" draggable={false}
          onLoad={(event) => {
            const image = event.currentTarget
            if (image.naturalWidth > 0 && image.naturalHeight > 0) {
              setDecoded(asset.url)
              setAspect(image.naturalWidth / image.naturalHeight)
            } else asset.fail('原页图像无法显示，请重试。')
          }} onError={() => asset.fail('原页图像无法显示，请重试。')} />
        {status === 'ready' ? <>
          {blocks.map((block) => <div key={block.id} aria-hidden="true" style={rectStyle(block.rect)}
            className="pointer-events-none absolute border border-dashed border-amber-500/80" />)}
          {boxes.map((box) => {
            const rect = drag && drag.kind !== 'draw' && drag.box.id === box.id ? drag.current : box.rect
            const active = box.id === selectedId
            return <div key={box.id} style={{ ...rectStyle(rect), borderColor: box.error ? '#dc2626' : box.color, backgroundColor: active ? `${box.color}1f` : 'transparent', zIndex: active ? 20 : box.related ? 15 : 10 }}
              className={`absolute ${active ? 'border-[3px]' : 'border-2'} ${box.error ? 'border-dashed' : ''} ${!active && !box.related && selectedId ? 'opacity-60' : ''}`}>
              <button type="button" aria-label={`${box.label}${box.error ? '（待修）' : ''}`} aria-pressed={active}
                onPointerDown={(event) => startBox(event, box, null)} onFocus={() => { if (!active) onSelect(box) }}
                className={`absolute inset-0 size-full ${box.editable && !readOnly ? 'cursor-move' : 'cursor-pointer'}`} />
              <span className="pointer-events-none absolute -top-px left-0 -translate-y-full whitespace-nowrap rounded-t px-1 text-[11px] font-medium leading-4 text-white"
                style={{ backgroundColor: box.error ? '#dc2626' : box.color }}>{box.label}</span>
              {active && box.editable && !readOnly ? HANDLES.map((handle) => <span key={handle} aria-hidden="true"
                onPointerDown={(event) => startBox(event, box, handle)} style={{ ...HANDLE_POSITION[handle], borderColor: box.color }}
                className="absolute z-30 size-3 -translate-x-1/2 -translate-y-1/2 rounded-sm border-2 bg-white" />) : null}
            </div>
          })}
          {drag?.kind === 'draw' && drag.current ? <div aria-hidden="true" style={rectStyle(drag.current)}
            className="pointer-events-none absolute z-40 border-2 border-dashed border-blue-600 bg-blue-500/10" /> : null}
        </> : null}
      </> : null}
      {!asset.error && status !== 'ready' ? <p role="status" className="absolute inset-0 flex items-center justify-center text-sm text-slate-500">正在加载第 {page} 页原页…</p> : null}
    </div>
  </div>
}

function rectStyle(rect: readonly number[]): CSSProperties {
  const value = asPageRect(rect)
  if (!value) return { display: 'none' }
  const [x0, y0, x1, y1] = value
  return { left: `${x0 / 10}%`, top: `${y0 / 10}%`, width: `${(x1 - x0) / 10}%`, height: `${(y1 - y0) / 10}%` }
}
