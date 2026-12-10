'use client'

import { isAxiosError } from 'axios'
import { useEffect, useRef, useState, type PointerEvent } from 'react'
import type { SolutionFigureRect } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

const extent = 1000
const coordinateLabels = ['左', '上', '右', '下']
type Point = [number, number]

interface Selection {
  id: number
  rect: SolutionFigureRect
}

export interface SolutionFigureRevision {
  version: number
  savedRects: SolutionFigureRect[]
  save: (rects: SolutionFigureRect[], reason: string, confirmFewer: boolean) => Promise<boolean>
}

export type SolutionFigureRefresh = { revision: SolutionFigureRevision } | { message: string }

const sourceConflictMessages = new Set([
  '题干公式的原始图片无法核验，请重新加载',
  '题干公式的既有核验已失效，请重新核对',
  '解析原图已变化，请重新加载',
])

function bounds(start: Point, end: Point): SolutionFigureRect {
  return [Math.min(start[0], end[0]), Math.min(start[1], end[1]), Math.max(start[0], end[0]), Math.max(start[1], end[1])]
}

function imagePoint(event: PointerEvent<HTMLDivElement>): Point {
  const image = event.currentTarget.getBoundingClientRect()
  const scale = (value: number, size: number) => Math.round(Math.max(0, Math.min(1, value / size)) * extent)
  return [scale(event.clientX - image.left, image.width), scale(event.clientY - image.top, image.height)]
}

function validRect(rect: number[]): rect is SolutionFigureRect {
  return rect.length === 4 && rect.every((n) => Number.isFinite(n) && n >= 0 && n <= extent)
    && rect[0] < rect[2] && rect[1] < rect[3]
}

export function savedSolutionFigureRects(evidence: unknown, sourcePartId: string): SolutionFigureRect[] {
  const refs = (evidence as { figure_refs?: unknown } | null | undefined)?.figure_refs
  if (!Array.isArray(refs)) return []
  return refs.flatMap((ref) => ref?.kind === 'zjw_solution_crop' && ref.source_part_id === sourcePartId
    && Array.isArray(ref.rect) && validRect(ref.rect) ? [ref.rect] : [])
}

export function SolutionFigureEditor({
  imageUrl,
  initialRevision,
  disabled,
  onRefresh,
  onClose,
  onImageError,
}: {
  imageUrl: string
  initialRevision: SolutionFigureRevision
  disabled: boolean
  onRefresh: (version: number) => Promise<SolutionFigureRefresh>
  onClose: () => void
  onImageError: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const nextId = useRef(initialRevision.savedRects.length)
  const start = useRef<Point | null>(null)
  const [selections, setSelections] = useState<Selection[]>(() => initialRevision.savedRects.map((rect, id) => ({ id, rect })))
  const [selected, setSelected] = useState<number | null>(null)
  const [coordinates, setCoordinates] = useState<string[]>(['', '', '', ''])
  const [dragRect, setDragRect] = useState<SolutionFigureRect | null>(null)
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [confirmFewer, setConfirmFewer] = useState(false)
  const [conflict, setConflict] = useState<{ version: number; message: string } | null>(null)
  const [latest, setLatest] = useState<SolutionFigureRevision | null>(null)
  const [confirmedLatest, setConfirmedLatest] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const revision = latest ?? initialRevision
  const savedRects = revision.savedRects
  const selectedRect = selections.find((entry) => entry.id === selected)?.rect
  const pendingCoordinates = selectedRect
    ? coordinates.some((value, index) => value === '' || Number(value) !== selectedRect[index])
    : coordinates.some((value) => value !== '')
  const fewer = selections.length < savedRects.length

  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])

  const select = (selection: Selection | null) => {
    setSelected(selection?.id ?? null)
    setCoordinates(selection ? selection.rect.map(String) : ['', '', '', ''])
    setError(null)
  }

  const applyRect = (rect: number[]) => {
    if (!validRect(rect)) {
      setError('请输入原图范围内的有效图框。')
      return
    }
    if (selections.some(({ id, rect: existing }) => id !== selected && existing.every((value, i) => value === rect[i]))) {
      setError('此图框已存在。')
      return
    }
    if (selected === null && selections.length >= 32) {
      setError('每次最多保存 32 幅解析配图。')
      return
    }
    const replacement = { id: selected ?? nextId.current++, rect }
    setSelections(selected === null
      ? [...selections, replacement]
      : selections.map((entry) => entry.id === selected ? replacement : entry))
    select(null)
  }

  const move = (index: number, offset: number) => {
    const updated = [...selections]
    const [entry] = updated.splice(index, 1)
    updated.splice(index + offset, 0, entry)
    setSelections(updated)
  }

  const remove = (id: number) => {
    setSelections(selections.filter((entry) => entry.id !== id))
    setConfirmFewer(false)
    if (selected === id) select(null)
  }

  const save = async () => {
    setError(null)
    try {
      if (await revision.save(selections.map(({ rect }) => rect), reason.trim(), fewer && confirmFewer)) onClose()
    } catch (cause) {
      const view = toErrorView(cause)
      if (view.conflict || (isAxiosError(cause) && cause.response?.status === 409)) {
        const detail: unknown = isAxiosError(cause) ? cause.response?.data?.error?.message : null
        const message = typeof detail === 'string' && sourceConflictMessages.has(detail) ? detail : '候选题版本已变化'
        setConflict({ version: revision.version, message })
        setLatest(null)
        setConfirmedLatest(false)
        setConfirmFewer(false)
      } else {
        setError(view.message)
      }
    }
  }

  const refresh = async () => {
    if (!conflict || refreshing) return
    setRefreshing(true)
    setError(null)
    try {
      const result = await onRefresh(conflict.version)
      if ('revision' in result) {
        setLatest(result.revision)
        setConflict(null)
      } else {
        setError(result.message)
      }
    } catch (cause) {
      setError(toErrorView(cause).message)
    } finally {
      setRefreshing(false)
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby="solution-crop-title"
      className="m-auto w-[min(94vw,70rem)] max-w-none rounded-xl p-0 text-slate-900 shadow-xl backdrop:bg-slate-950/60"
      onCancel={(event) => { event.preventDefault(); if (!disabled) onClose() }}
      onKeyDown={(event) => event.stopPropagation()}
    >
      <div className="flex max-h-[90dvh] flex-col">
        <header className="flex items-start justify-between gap-3 border-b border-slate-200 p-4">
          <div>
            <h2 id="solution-crop-title" className="font-semibold">框选解析配图</h2>
            <p className="mt-1 text-sm text-slate-600">拖动框选一幅图。选择已有图框后可重画，右侧列表的顺序将用于展示。</p>
          </div>
          <button type="button" onClick={onClose} disabled={disabled} className="rounded border border-slate-300 px-3 py-1.5 text-sm">取消</button>
        </header>
        <div className="grid min-h-0 overflow-auto lg:grid-cols-[minmax(0,1fr)_19rem]">
          <div className="bg-slate-100 p-3 lg:max-h-[70dvh] lg:overflow-auto">
            <div
              className="relative w-full cursor-crosshair touch-pinch-zoom select-none bg-white"
              onPointerDown={(event) => {
                if (disabled || event.button !== 0 || !event.isPrimary) return
                event.currentTarget.setPointerCapture(event.pointerId)
                start.current = imagePoint(event)
              }}
              onPointerMove={(event) => { if (start.current) setDragRect(bounds(start.current, imagePoint(event))) }}
              onPointerUp={(event) => {
                if (!start.current) return
                const rect = bounds(start.current, imagePoint(event))
                start.current = null
                setDragRect(null)
                if (!disabled && validRect(rect)) applyRect(rect)
              }}
              onPointerCancel={() => { start.current = null; setDragRect(null) }}
            >
              {/* eslint-disable-next-line @next/next/no-img-element -- 原图来自已授权的材料 Blob。 */}
              <img src={imageUrl} alt="用于框选配图的解析原图" draggable={false} onError={onImageError} className="block h-auto w-full" />
              {latest?.savedRects.map((rect, index) => <FigureBox key={index} rect={rect} label={index + 1} active={false} saved />)}
              {selections.map(({ id, rect }, index) => (
                <FigureBox key={id} rect={rect} label={index + 1} active={id === selected} />
              ))}
              {dragRect ? <FigureBox rect={dragRect} active /> : null}
            </div>
          </div>
          <div className="space-y-3 border-slate-200 p-4 lg:max-h-[70dvh] lg:overflow-auto lg:border-l">
            {conflict ? (
              <div className="space-y-2 rounded border border-amber-200 bg-amber-50 p-2 text-sm text-amber-950">
                <p role="status">{conflict.message}，已保留当前图框和理由。请加载最新版本后核对。</p>
                <button type="button" onClick={() => void refresh()} disabled={disabled || refreshing} className="rounded border border-amber-400 px-2 py-1 font-medium disabled:opacity-50">
                  {refreshing ? '正在加载最新版本…' : '加载最新版本'}
                </button>
              </div>
            ) : null}
            {latest ? (
              <div className="space-y-2 rounded border border-amber-200 bg-amber-50 p-2 text-sm text-amber-950">
                <p>最新版本 v{latest.version}，有 {latest.savedRects.length} 幅已保存配图。橙色虚线为已保存图框，蓝框为当前草稿。</p>
                <label className="flex items-start gap-2">
                  <input type="checkbox" checked={confirmedLatest} disabled={disabled} onChange={(event) => setConfirmedLatest(event.target.checked)} className="mt-1" />
                  我已核对最新版本，将用当前选框替换已保存的解析配图。
                </label>
              </div>
            ) : null}
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-medium">配图顺序（{selections.length} 幅）</h3>
              {selected !== null ? <button type="button" onClick={() => select(null)} disabled={disabled} className="text-sm text-blue-700">结束编辑此框</button> : null}
            </div>
            <ol aria-label="解析配图顺序" className="space-y-2">
              {selections.map((entry, index) => (
                <li key={entry.id} className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 p-2 text-sm">
                  <button type="button" aria-pressed={selected === entry.id} onClick={() => select(entry)} disabled={disabled} className="rounded px-1 font-medium text-blue-700 aria-pressed:bg-blue-100">编辑第 {index + 1} 幅</button>
                  <div className="flex gap-2">
                    <button type="button" aria-label={`上移第 ${index + 1} 幅`} disabled={disabled || index === 0} onClick={() => move(index, -1)} className="disabled:opacity-35">上移</button>
                    <button type="button" aria-label={`下移第 ${index + 1} 幅`} disabled={disabled || index === selections.length - 1} onClick={() => move(index, 1)} className="disabled:opacity-35">下移</button>
                    <button type="button" aria-label={`移除第 ${index + 1} 幅`} disabled={disabled} onClick={() => remove(entry.id)} className="text-red-700">移除</button>
                  </div>
                </li>
              ))}
            </ol>
            <fieldset className="rounded border border-slate-200 p-2" disabled={disabled}>
              <legend className="px-1 text-xs text-slate-600">图框坐标（原图 0–1000）</legend>
              <div className="grid grid-cols-4 gap-1">
                {coordinateLabels.map((label, index) => (
                  <label key={label} className="grid gap-1 text-xs">
                    {label}
                    <input aria-label={`图框${label}`} type="number" min={0} max={extent} value={coordinates[index]} onChange={(event) => {
                      const value = event.target.value
                      setCoordinates(coordinates.map((coordinate, i) => i === index ? value : coordinate))
                    }} className="w-full rounded border border-slate-300 px-1 py-1.5" />
                  </label>
                ))}
              </div>
              <button type="button" disabled={coordinates.some((value) => !value.trim())} onClick={() => applyRect(coordinates.map(Number))} className="mt-2 rounded border border-slate-300 px-2 py-1 text-xs disabled:opacity-50">应用图框</button>
            </fieldset>
            {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
            <label className="grid gap-1 text-sm">
              补图理由
              <textarea rows={2} maxLength={4000} disabled={disabled} value={reason} onChange={(event) => setReason(event.target.value)} className="rounded border border-slate-300 p-2" />
            </label>
            {fewer ? (
              <label className="flex items-start gap-2 rounded border border-amber-200 bg-amber-50 p-2 text-sm text-amber-950">
                <input type="checkbox" checked={confirmFewer} disabled={disabled} onChange={(event) => setConfirmFewer(event.target.checked)} className="mt-1" />
                {selections.length === 0
                  ? '我已重新对照原图，确认这张解析原图没有配图。'
                  : `我已重新对照原图，确认配图从 ${savedRects.length} 幅调整为 ${selections.length} 幅。`}
              </label>
            ) : null}
          </div>
        </div>
        <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 p-4">
          <p className="text-sm text-slate-600">{pendingCoordinates ? '请先应用修改后的图框坐标。' : '保存后请核对解析配图并重新通过审核。'}</p>
          <button type="button" disabled={disabled || conflict !== null || (latest !== null && !confirmedLatest) || pendingCoordinates || (fewer && !confirmFewer) || (!selections.length && !fewer) || !reason.trim()} onClick={() => void save()} className="rounded bg-slate-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">保存解析配图</button>
        </footer>
      </div>
    </dialog>
  )
}

function FigureBox({ rect: [left, top, right, bottom], label, active, saved = false }: {
  rect: SolutionFigureRect
  label?: number
  active: boolean
  saved?: boolean
}) {
  return <span
    className={`pointer-events-none absolute border-2 ${saved ? 'border-dashed border-amber-600' : active ? 'border-indigo-700 bg-indigo-400/15' : 'border-blue-500 bg-blue-400/10'}`}
    style={{ left: `${left / 10}%`, top: `${top / 10}%`, width: `${(right - left) / 10}%`, height: `${(bottom - top) / 10}%` }}
  >
    {label === undefined ? null : <span className={`absolute top-0 px-1 text-xs text-white ${saved ? 'right-0 bg-amber-700' : 'left-0 bg-blue-700'}`}>{label}</span>}
  </span>
}
