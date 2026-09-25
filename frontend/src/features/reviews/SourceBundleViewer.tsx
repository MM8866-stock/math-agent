'use client'

import { useEffect, useRef, useState } from 'react'

import {
  getCandidateFigure,
  getCandidateSourcePart,
  getCandidateSourcePdf,
  getImportPagePreview,
  getSourceComparison,
  type SourceComparisonDto,
  type SourceComparisonPartDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import {
  comparisonAgrees,
  fieldLabel,
  pageRectFromImageBox,
  parseOriginalPage,
  partRect,
  rectWithinPart,
  roleLabel,
  shortHash,
  sourceStateLabel,
} from './sourceReview'

export interface SourceReadiness {
  ready: boolean
  version: number | null
  bundleHash: string | null
  contentHash: string | null
  reason: string | null
}

interface SupplementRequest {
  sourcePartId: string
  rect: [number, number, number, number]
  reason: string
}

interface SourceBundleViewerProps {
  candidateId: string
  bundleHash: string
  contentHash: string
  problems?: readonly string[]
  onReadiness?: (readiness: SourceReadiness) => void
  onSupplement?: (request: SupplementRequest) => void
  supplementDisabled?: boolean
  supplementNote?: string | null
}

interface LoadedBundle {
  comparison: SourceComparisonDto
  pdfUrl: string
  partUrls: Record<string, string>
  pageUrls: Record<number, string>
  figureUrls: Record<string, string>
  issues: string[]
}

export function SourceBundleViewer({
  candidateId,
  bundleHash,
  contentHash,
  problems = [],
  onReadiness,
  onSupplement,
  supplementDisabled = false,
  supplementNote = null,
}: SourceBundleViewerProps) {
  const [attempt, setAttempt] = useState(0)
  const [failure, setFailure] = useState<string | null>(null)
  const [loaded, setLoaded] = useState<LoadedBundle | null>(null)
  const [pickedPartId, setPickedPartId] = useState<string | null>(null)
  const readinessRef = useRef(onReadiness)

  useEffect(() => {
    readinessRef.current = onReadiness
  }, [onReadiness])

  const problemKey = problems.join('\0')

  useEffect(() => {
    const controller = new AbortController()
    const urls: string[] = []
    let active = true
    const expected = { candidateId, bundleHash, contentHash }
    const currentProblems = problemKey ? problemKey.split('\0') : []
    const report = (readiness: SourceReadiness) => {
      if (active) readinessRef.current?.(readiness)
    }
    void loadBundle(expected, currentProblems, controller.signal, urls)
      .then((result) => {
        if (!active) return
        if (result.kind === 'failed') {
          setLoaded(null)
          setFailure(result.message)
          report({ ready: false, version: null, bundleHash, contentHash, reason: result.message })
          return
        }
        setFailure(null)
        setLoaded(result.bundle)
        const blocked = result.bundle.issues[0] ?? null
        report({
          ready: blocked === null,
          version: result.bundle.comparison.version,
          bundleHash: result.bundle.comparison.bundle_hash,
          contentHash: result.bundle.comparison.content_hash,
          reason: blocked,
        })
      })
      .catch((reason: unknown) => {
        if (!active || controller.signal.aborted) return
        const message = toErrorView(reason).message
        setLoaded(null)
        setFailure(message)
        report({ ready: false, version: null, bundleHash, contentHash, reason: message })
      })
    return () => {
      active = false
      controller.abort()
      urls.forEach((url) => URL.revokeObjectURL(url))
    }
  }, [attempt, bundleHash, candidateId, contentHash, problemKey])


  const comparison = loaded?.comparison
  const selected = comparison?.parts.find((part) => part.part_id === pickedPartId) ?? comparison?.parts[0]
  const fieldGroups = comparison ? fieldGroupsFor(comparison) : []

  return (
    <section aria-label="确认材料对照" className="flex min-h-[42rem] min-w-0 flex-col rounded-xl border border-slate-200 bg-white p-4">
      <div>
        <h2 className="font-semibold text-slate-950">确认材料对照</h2>
        <p className="mt-1 text-xs text-slate-500">对照的是已确认的逐题材料，不是整卷 Markdown，也不是示意图。</p>
      </div>
      {failure ? (
        <div role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">
          <p>{failure}</p>
          <p className="mt-1">确认材料没有加载完成，不能据此通过。</p>
          <button type="button" onClick={() => setAttempt((value) => value + 1)} className="mt-3 rounded-lg border border-red-300 bg-white px-3 py-1.5 text-xs font-medium">重试加载确认材料</button>
        </div>
      ) : null}
      {!comparison || !loaded || !selected ? (
        failure ? null : <p role="status" className="mt-4 text-sm text-slate-600">正在加载确认材料…</p>
      ) : (
        <div className="mt-4 space-y-4">
          <div className="flex flex-wrap gap-2 text-xs text-slate-600">
            <span className="rounded-full bg-slate-100 px-2 py-1">材料修订 v{comparison.region_revision ?? '未知'}</span>
            <span className="rounded-full bg-slate-100 px-2 py-1" title={comparison.bundle_hash}>材料 {shortHash(comparison.bundle_hash)}</span>
            <span className="rounded-full bg-slate-100 px-2 py-1" title={comparison.content_hash}>内容 {shortHash(comparison.content_hash)}</span>
            <span className="rounded-full bg-slate-100 px-2 py-1">答案：{sourceStateLabel(comparison.answer_state)}</span>
            <span className="rounded-full bg-slate-100 px-2 py-1">解析：{sourceStateLabel(comparison.solution_state)}</span>
          </div>
          {loaded.issues.map((issue) => <p key={issue} role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{issue}</p>)}
          <div className="flex flex-wrap gap-2" role="group" aria-label="已确认片段">
            {comparison.parts.map((part, index) => (
              <button
                key={part.part_id}
                type="button"
                aria-pressed={part.part_id === selected.part_id}
                onClick={() => setPickedPartId(part.part_id)}
                className={`rounded-lg border px-3 py-2 text-left text-xs ${part.part_id === selected.part_id ? 'border-blue-500 bg-blue-50 text-blue-800' : 'border-slate-200 text-slate-600'}`}
              >
                片段 {index + 1} · {roleLabel(part.role)} · 第 {part.page_no ?? '未知'} 页 · {part.part_id}
              </button>
            ))}
          </div>
          <div className="grid gap-3 lg:grid-cols-2">
            <figure className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <figcaption className="mb-2 text-xs font-medium text-slate-700">片段图像 · {roleLabel(selected.role)} · {selected.part_id}</figcaption>
              {loaded.partUrls[selected.part_id] ? (
                // eslint-disable-next-line @next/next/no-img-element -- blob from the authenticated API cannot use the image optimizer.
                <img src={loaded.partUrls[selected.part_id]} alt={`片段 ${selected.part_id}`} className="max-h-80 w-full object-contain" />
              ) : <p className="text-sm text-red-700">这一片段的图像没有加载，不能用示意图代替。</p>}
            </figure>
            <figure className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <figcaption className="mb-2 text-xs font-medium text-slate-700">对应原页 · 第 {selected.page_no ?? '未知'} 页</figcaption>
              {selected.page_no !== null && loaded.pageUrls[selected.page_no] ? (
                // eslint-disable-next-line @next/next/no-img-element -- blob from the authenticated API cannot use the image optimizer.
                <img src={loaded.pageUrls[selected.page_no]} alt={`第 ${selected.page_no} 页原页`} className="max-h-80 w-full object-contain" />
              ) : <p className="text-sm text-red-700">对应原页没有加载，不能用示意图代替。</p>}
            </figure>
          </div>
          {onSupplement ? (
            <PartSupplement
              key={selected.part_id}
              part={selected}
              imageUrl={loaded.partUrls[selected.part_id]}
              disabled={supplementDisabled}
              note={supplementNote}
              onSubmit={onSupplement}
            />
          ) : null}
          <div className="rounded-lg border border-slate-200 p-3">
            <h3 className="text-sm font-medium text-slate-800">逐题材料 PDF</h3>
            <iframe title="逐题材料 PDF" src={loaded.pdfUrl} className="mt-2 h-72 w-full rounded-md bg-white" />
          </div>
          <div className="space-y-2">
            <h3 className="text-sm font-medium text-slate-800">字段对应片段</h3>
            {fieldGroups.length ? fieldGroups.map((group) => (
              <p key={group.field} className="text-xs text-slate-600">{fieldLabel(group.field)}：{group.partIds.join('、')}</p>
            )) : <p className="text-xs text-slate-500">这份材料没有字段对应关系。</p>}
          </div>
          {comparison.figure_assets.length ? (
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-800">配图资产</h3>
              {comparison.figure_assets.map((figure) => {
                const key = figure.artifact_id || figure.figure_id || 'missing'
                const url = figure.artifact_id ? loaded.figureUrls[figure.artifact_id] : undefined
                return (
                  <figure key={key} className="rounded-lg border border-slate-200 p-2">
                    <figcaption className="text-xs text-slate-600">{figure.figure_id || '未命名配图'} · 来源片段 {figure.source_part_id || '未知'}</figcaption>
                    {url ? (
                      // eslint-disable-next-line @next/next/no-img-element -- blob from the authenticated API cannot use the image optimizer.
                      <img src={url} alt={figure.figure_id || '配图'} className="mt-2 max-h-40 object-contain" />
                    ) : <p className="mt-2 text-xs text-amber-800">这张配图还没有可核对的图像。</p>}
                  </figure>
                )
              })}
            </div>
          ) : null}
        </div>
      )}
    </section>
  )
}

async function loadBundle(
  expected: { candidateId: string; bundleHash: string; contentHash: string },
  problems: readonly string[],
  signal: AbortSignal,
  urls: string[],
): Promise<{ kind: 'ok'; bundle: LoadedBundle } | { kind: 'failed'; message: string }> {
  const comparison = await getSourceComparison(expected.candidateId, signal)
  if (!comparisonAgrees(comparison, expected)) {
    return { kind: 'failed', message: '确认材料与当前题目不一致，不能据此通过。' }
  }
  const partIds = new Set(comparison.parts.map((part) => part.part_id))
  const issues = materialIssues(comparison, problems, partIds)
  try {
    const pdf = await getCandidateSourcePdf(expected.candidateId, signal)
    const pdfUrl = URL.createObjectURL(pdf)
    urls.push(pdfUrl)
    const partUrls: Record<string, string> = {}
    for (const part of comparison.parts) {
      const blob = await getCandidateSourcePart(expected.candidateId, part.part_id, signal)
      const url = URL.createObjectURL(blob)
      urls.push(url)
      partUrls[part.part_id] = url
    }
    const pageUrls: Record<number, string> = {}
    const pages = new Map<number, string>()
    comparison.parts.forEach((part) => {
      const located = parseOriginalPage(part.page_preview_path)
      if (located && part.page_no === located.page) pages.set(located.page, located.jobId)
    })
    for (const [page, jobId] of pages) {
      const blob = await getImportPagePreview(jobId, page, signal)
      const url = URL.createObjectURL(blob)
      urls.push(url)
      pageUrls[page] = url
    }
    const figureUrls: Record<string, string> = {}
    for (const figure of comparison.figure_assets) {
      if (!figure.artifact_id || !ownedFigurePath(expected.candidateId, figure.artifact_id, figure.path)) continue
      const blob = await getCandidateFigure(expected.candidateId, figure.artifact_id, signal)
      const url = URL.createObjectURL(blob)
      urls.push(url)
      figureUrls[figure.artifact_id] = url
    }
    const missingPage = comparison.parts.some((part) => typeof part.page_no === 'number' && !pageUrls[part.page_no])
    if (missingPage) issues.push('有确认片段缺少对应原页，不能据此通过。')
    return { kind: 'ok', bundle: { comparison, pdfUrl, partUrls, pageUrls, figureUrls, issues } }
  } catch (reason) {
    if (signal.aborted) throw reason
    return { kind: 'failed', message: toErrorView(reason).message }
  }
}

function materialIssues(comparison: SourceComparisonDto, problems: readonly string[], partIds: Set<string>): string[] {
  const issues: string[] = []
  if (problems.includes('figure_asset_missing')) issues.push('配图缺失，需要处理后再通过。')
  comparison.figure_assets.forEach((figure) => {
    if (figure.source_part_id && !partIds.has(figure.source_part_id)) {
      const name = figure.figure_id || figure.artifact_id || '未命名'
      issues.push(`配图 ${name} 的归属片段不在已确认材料中。`)
    }
  })
  return issues
}

function fieldGroupsFor(comparison: SourceComparisonDto): Array<{ field: string; partIds: string[] }> {
  return Object.entries(comparison.field_refs).flatMap(([field, partIds]) => {
    if (!Array.isArray(partIds)) return []
    const ids = partIds.filter((item): item is string => typeof item === 'string' && item.length > 0)
    return ids.length ? [{ field, partIds: ids }] : []
  })
}

function ownedFigurePath(candidateId: string, artifactId: string, path: string | null): boolean {
  if (path === null) return true
  return path === `/api/v1/question-candidates/${candidateId}/figures/${artifactId}`
}

export function selectedPart(parts: SourceComparisonPartDto[], pickedPartId: string | null): SourceComparisonPartDto | undefined {
  return parts.find((part) => part.part_id === pickedPartId) ?? parts[0]
}

const REOPEN_CROP = '这个范围超出了已确认片段。请回到第一次裁剪审核重开，当前页不会修改原确认包。'

function PartSupplement({
  part,
  imageUrl,
  disabled,
  note,
  onSubmit,
}: {
  part: SourceComparisonPartDto
  imageUrl: string | undefined
  disabled: boolean
  note: string | null
  onSubmit: (request: SupplementRequest) => void
}) {
  const bounds = partRect(part)
  const [values, setValues] = useState<[string, string, string, string]>(['', '', '', ''])
  const [box, setBox] = useState<{ x: number; y: number; width: number; height: number } | null>(null)
  const [reason, setReason] = useState('')
  const [localError, setLocalError] = useState<string | null>(null)
  const drag = useRef<{ start: { x: number; y: number }; current: { x: number; y: number } } | null>(null)


  const updateValue = (index: 0 | 1 | 2 | 3, value: string) => {
    setValues((current) => {
      const next = [...current] as [string, string, string, string]
      next[index] = value
      return next
    })
    setBox(null)
  }

  const pointOf = (event: { clientX: number; clientY: number; currentTarget: HTMLDivElement }) => {
    const area = event.currentTarget.getBoundingClientRect()
    if (area.width <= 0 || area.height <= 0) return null
    return {
      x: Math.min(100, Math.max(0, ((event.clientX - area.left) / area.width) * 100)),
      y: Math.min(100, Math.max(0, ((event.clientY - area.top) / area.height) * 100)),
    }
  }

  const applyDrag = (session: { start: { x: number; y: number }; current: { x: number; y: number } }) => {
    if (!bounds) return
    const next = {
      x: Math.min(session.start.x, session.current.x),
      y: Math.min(session.start.y, session.current.y),
      width: Math.abs(session.current.x - session.start.x),
      height: Math.abs(session.current.y - session.start.y),
    }
    setBox(next)
    if (next.width < 1 || next.height < 1) return
    const page = pageRectFromImageBox(bounds, next)
    if (!page) {
      setLocalError(REOPEN_CROP)
      return
    }
    setLocalError(null)
    setValues(page.map((item) => String(item)) as [string, string, string, string])
  }

  const submit = () => {
    const numbers = values.map((item) => Number(item))
    const rect = numbers.length === 4 && numbers.every((item) => Number.isFinite(item))
      ? partRect({ rect: numbers })
      : null
    if (!bounds || !rect || !rectWithinPart(bounds, rect)) {
      setLocalError(REOPEN_CROP)
      return
    }
    if (!reason.trim()) return
    setLocalError(null)
    onSubmit({ sourcePartId: part.part_id, rect, reason: reason.trim() })
  }

  return (
    <section aria-label="受限补图" className="rounded-lg border border-slate-200 p-3">
      <h3 className="text-sm font-medium text-slate-800">在已确认片段内补图</h3>
      <p className="mt-1 text-xs text-slate-500">只能框选当前片段 {part.part_id} 里面的范围。越界要回到第一次裁剪审核重开，这里不会改原确认包。</p>
      {note ? <p role="status" className="mt-2 text-xs text-amber-800">{note}</p> : null}
      {!bounds || !imageUrl ? <p className="mt-2 text-sm text-red-700">这个片段没有可框选的图像或原页范围，不能在这里补图。</p> : (
        <div
          className="relative mt-3 inline-block max-w-full touch-none"
          onPointerDown={(event) => {
            if (disabled) return
            const point = pointOf(event)
            if (!point) return
            event.currentTarget.setPointerCapture(event.pointerId)
            drag.current = { start: point, current: point }
            setBox({ x: point.x, y: point.y, width: 0, height: 0 })
          }}
          onPointerMove={(event) => {
            if (!drag.current) return
            const point = pointOf(event)
            if (!point) return
            drag.current = { ...drag.current, current: point }
            const session = drag.current
            setBox({
              x: Math.min(session.start.x, session.current.x),
              y: Math.min(session.start.y, session.current.y),
              width: Math.abs(session.current.x - session.start.x),
              height: Math.abs(session.current.y - session.start.y),
            })
          }}
          onPointerUp={() => {
            const session = drag.current
            drag.current = null
            if (session) applyDrag(session)
          }}
        >
          {/* eslint-disable-next-line @next/next/no-img-element -- blob from the authenticated API cannot use the image optimizer. */}
          <img src={imageUrl} alt={`补图选框 ${part.part_id}`} className="block max-h-80 max-w-full" />
          {box ? <div className="pointer-events-none absolute border-2 border-blue-600 bg-blue-500/20" style={{ left: `${box.x}%`, top: `${box.y}%`, width: `${box.width}%`, height: `${box.height}%` }} /> : null}
        </div>
      )}
      <div className="mt-3 grid grid-cols-4 gap-2">
        {(['补图左边界', '补图上边界', '补图右边界', '补图下边界'] as const).map((label, index) => (
          <label key={label} className="grid gap-1 text-xs text-slate-600">
            {label.slice(2)}
            <input
              aria-label={label}
              inputMode="decimal"
              disabled={disabled || !bounds}
              value={values[index] ?? ''}
              onChange={(event) => updateValue(index as 0 | 1 | 2 | 3, event.target.value)}
              className="rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
            />
          </label>
        ))}
      </div>
      <label className="mt-3 grid gap-1 text-xs text-slate-600">
        补图理由
        <textarea aria-label="补图理由" value={reason} disabled={disabled} rows={2} maxLength={4000} onChange={(event) => setReason(event.target.value)} className="rounded-lg border border-slate-300 px-2 py-1.5 text-sm" />
      </label>
      {localError ? <p role="alert" className="mt-2 text-sm text-red-700">{localError}</p> : null}
      <button type="button" disabled={disabled || !bounds || !imageUrl || !reason.trim()} onClick={submit} className="mt-3 rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:opacity-50">提交补图</button>
    </section>
  )
}
