// 模块职责：前端业务功能模块（frontend/src/features/reviews/SourceBundleViewer.tsx）。
/**
 * 模块职责：确认材料包的来源对照视图，含材料解码校验与补图/退回裁剪入口。
 */

'use client'

import { useEffect, useMemo, useRef, useState } from 'react'

import type { SourceComparisonDto, SourceComparisonPartDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { MineruReuseStatus } from './MineruReuseStatus'
import {
  candidateFigureAssets,
  fieldLabel,
  figureAssetKey,
  FIGURE_IMAGE_PROBLEM,
  loadSourceMaterials,
  PAGE_IMAGE_PROBLEM,
  pageRectFromImageBox,
  partRect,
  PART_IMAGE_PROBLEM,
  rectWithinPart,
  refreshSourceMaterials,
  roleLabel,
  shortHash,
  sourceJobId,
  sourceStateLabel,
  type CandidateFigureSource,
  type LoadedSourceMaterials,
} from './sourceReview'

/** 材料可审状态：是否就绪、绑定的版本与哈希，以及不就绪的原因。 */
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
  /** 候选当前的补图资产（候选 DTO 的 figures），确认包里没有这些图。 */
  figures?: unknown
  /** 候选的 split_evidence，用来读取补图后的 figure_refs。 */
  evidence?: unknown
  onReadiness?: (readiness: SourceReadiness) => void
  onSupplement?: (request: SupplementRequest) => void
  supplementDisabled?: boolean
  supplementNote?: string | null
  /** 发现裁漏内容时的退回入口；旧候选没有确认材料和裁剪任务，调用方不传。 */
  onReopenCrop?: (jobId: string) => void
  reopenDisabled?: boolean
  onReparse?: () => void
  reparseDisabled?: boolean
  regenerationStatus?: string | null
  regenerationError?: string | null
}

/** 一次成功加载的材料，连同它对应的材料身份与已核对的摘要。 */
interface LoadedState {
  /** 材料身份（不含内容摘要）：候选、材料包、问题与候选补图。 */
  materialKey: string
  /** 加载时核对过的候选 id 与两份摘要。 */
  expected: { candidateId: string; bundleHash: string; contentHash: string }
  bundle: LoadedSourceMaterials
}

/** 渲染确认材料对照：逐题材料、解码校验结果与补图/退回裁剪入口。 */
export function SourceBundleViewer({
  candidateId,
  bundleHash,
  contentHash,
  problems = [],
  figures,
  evidence,
  onReadiness,
  onSupplement,
  supplementDisabled = false,
  supplementNote = null,
  onReopenCrop,
  reopenDisabled = false,
  onReparse,
  reparseDisabled,
  regenerationStatus,
  regenerationError,
}: SourceBundleViewerProps) {
  const [attempt, setAttempt] = useState(0)
  const [failure, setFailure] = useState<string | null>(null)
  const [loadedState, setLoadedState] = useState<LoadedState | null>(null)
  const [imageFailure, setImageFailure] = useState<{ identity: string; message: string } | null>(null)
  const [pickedPartId, setPickedPartId] = useState<string | null>(null)
  const readinessRef = useRef(onReadiness)
  const loadedRef = useRef<LoadedState | null>(null)
  const urlsRef = useRef<string[]>([])
  const figureSourceRef = useRef<CandidateFigureSource>({ figures, evidence })

  useEffect(() => {
    readinessRef.current = onReadiness
  }, [onReadiness])

  const problemKey = problems.join('\0')
  // 候选补图只在候选当前 figures/split_evidence 里；按内容归一化，引用变化不算材料变化。
  const figureSignature = useMemo(
    () => JSON.stringify(candidateFigureAssets({ figures, evidence })),
    [figures, evidence],
  )
  useEffect(() => {
    figureSourceRef.current = { figures, evidence }
  }, [figures, evidence])

  // 材料身份：只随候选、材料包、问题与候选补图变化，不含内容摘要。
  // 保存正文只改内容摘要，这里不变，所以不会重下材料，也不会清掉未恢复的图片错误。
  const materialKey = `${attempt}:${candidateId}:${bundleHash}:${problemKey}:${figureSignature}`
  const imageProblem = imageFailure?.identity === materialKey ? imageFailure.message : null
  const noteImageProblem = (message: string) => {
    setImageFailure((current) => current?.identity === materialKey ? current : { identity: materialKey, message })
  }

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    const expected = { candidateId, bundleHash, contentHash }
    const currentProblems = problemKey ? problemKey.split('\0') : []
    const apply = (bundle: LoadedSourceMaterials) => {
      const state: LoadedState = { materialKey, expected, bundle }
      loadedRef.current = state
      setLoadedState(state)
    }
    const discard = (message: string) => {
      urlsRef.current.forEach((url) => URL.revokeObjectURL(url))
      urlsRef.current = []
      loadedRef.current = null
      setLoadedState(null)
      setFailure(message)
    }
    const fullLoad = async () => {
      // 整包重载前释放上一份材料；这是「不再使用」的释放点，保存后的刷新复用不在这里。
      urlsRef.current.forEach((url) => URL.revokeObjectURL(url))
      const urls: string[] = []
      urlsRef.current = urls
      // 补图资产只在候选当前 figures/figure_refs 里；确认包看不到它们，但要和确认包配图一起核对。
      const result = await loadSourceMaterials(expected, currentProblems, controller.signal, urls, figureSourceRef.current)
      if (!active) {
        urls.forEach((url) => URL.revokeObjectURL(url))
        if (urlsRef.current === urls) urlsRef.current = []
        return
      }
      if (result.kind === 'failed') {
        discard(result.message)
        return
      }
      setFailure(null)
      apply(result.bundle)
    }
    const refresh = async (previous: LoadedState) => {
      const result = await refreshSourceMaterials(expected, previous.bundle, controller.signal)
      if (!active) return
      if (result.kind === 'failed') {
        discard(result.message)
        return
      }
      if (result.kind === 'changed') {
        await fullLoad()
        return
      }
      setFailure(null)
      apply(result.bundle)
    }
    const run = async () => {
      const previous = loadedRef.current
      // 只换内容摘要时走轻量刷新：重取对照并重新核对，材料对象 URL 原样复用。
      const reusable = previous !== null
        && previous.materialKey === materialKey
        && previous.expected.candidateId === candidateId
        && previous.expected.bundleHash === bundleHash
        && previous.expected.contentHash !== contentHash
      if (reusable) await refresh(previous)
      else await fullLoad()
    }
    void run().catch((reason: unknown) => {
      if (!active || controller.signal.aborted) return
      discard(toErrorView(reason).message)
    })
    return () => {
      active = false
      controller.abort()
    }
  }, [bundleHash, candidateId, contentHash, materialKey, problemKey])

  // 只有整窗卸载才释放当前材料；保存后的刷新复用不释放。
  useEffect(() => () => {
    urlsRef.current.forEach((url) => URL.revokeObjectURL(url))
    urlsRef.current = []
  }, [])

  // 就绪只在这里上报：失败、图片错误，或已按当前摘要核对的材料。
  useEffect(() => {
    const report = (readiness: SourceReadiness) => readinessRef.current?.(readiness)
    if (failure) {
      report({ ready: false, version: null, bundleHash, contentHash, reason: failure })
      return
    }
    if (imageProblem) {
      report({ ready: false, version: null, bundleHash, contentHash, reason: imageProblem })
      return
    }
    if (!loadedState
      || loadedState.materialKey !== materialKey
      || loadedState.expected.candidateId !== candidateId
      || loadedState.expected.bundleHash !== bundleHash
      || loadedState.expected.contentHash !== contentHash) return
    const blocked = loadedState.bundle.issues[0] ?? null
    report({
      ready: blocked === null,
      version: loadedState.bundle.comparison.version,
      bundleHash: loadedState.bundle.comparison.bundle_hash,
      contentHash: loadedState.bundle.comparison.content_hash,
      reason: blocked,
    })
  }, [bundleHash, candidateId, contentHash, failure, imageProblem, loadedState, materialKey])

  const loaded = loadedState?.bundle ?? null


  const comparison = loaded?.comparison
  const isZjwQuestion = comparison?.source_type === 'zjw_question'
  const selected = comparison?.parts.find((part) => part.part_id === pickedPartId) ?? comparison?.parts[0]
  const fieldGroups = comparison ? fieldGroupsFor(comparison) : []
  // 候选 DTO 不带裁剪任务 id，只能从确认材料的受控预览路径读回来；读不到就不给退回入口。
  const jobId = comparison ? sourceJobId(comparison) : null

  return (
    <section aria-label="确认材料对照" className="flex min-h-[42rem] min-w-0 flex-col rounded-xl border border-slate-200 bg-white p-4">
      <div>
        <h2 className="font-semibold text-slate-950">原题对照</h2>
      </div>
      <MineruReuseStatus evidence={evidence} onReparse={onReparse} disabled={reparseDisabled} regenerationStatus={regenerationStatus} regenerationError={regenerationError} />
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
            <span>答案：{isZjwQuestion && comparison.answer_state === 'not_selected' ? '本次未采集' : sourceStateLabel(comparison.answer_state)}</span>
            <span>解析：{isZjwQuestion && comparison.solution_state === 'not_selected' ? '本次未采集' : sourceStateLabel(comparison.solution_state)}</span>
          </div>
          {loaded.issues.map((issue) => <p key={issue} role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{issue}</p>)}
          {imageProblem ? (
            <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
              {imageProblem}
              <button type="button" onClick={() => setAttempt((value) => value + 1)} className="ml-3 rounded-lg border border-amber-300 bg-white px-3 py-1.5 text-xs font-medium">重新加载确认材料</button>
            </p>
          ) : null}
          {comparison.parts.length > 1 ? <div className="flex flex-wrap gap-2" role="group" aria-label="已确认片段">
            {comparison.parts.map((part, index) => (
              <button
                key={part.part_id}
                type="button"
                aria-pressed={part.part_id === selected.part_id}
                onClick={() => setPickedPartId(part.part_id)}
                className={`rounded-lg border px-3 py-2 text-left text-xs ${part.part_id === selected.part_id ? 'border-blue-500 bg-blue-50 text-blue-800' : 'border-slate-200 text-slate-600'}`}
              >
                {roleLabel(part.role)}{!isZjwQuestion ? ` · 第 ${part.page_no ?? '未知'} 页` : ''}{comparison.parts.filter((item) => item.role === part.role).length > 1 ? ` · ${index + 1}` : ''}
              </button>
            ))}
          </div> : null}
          <div className={`grid gap-3 ${isZjwQuestion ? '' : 'lg:grid-cols-2'}`}>
            <figure className="bg-white">
              {loaded.partUrls[selected.part_id] ? (
                // eslint-disable-next-line @next/next/no-img-element -- blob from the authenticated API cannot use the image optimizer.
                <img src={loaded.partUrls[selected.part_id]} alt={`原题 · ${roleLabel(selected.role)}`} className="w-full object-contain" onError={() => noteImageProblem(PART_IMAGE_PROBLEM)} />
              ) : <p className="text-sm text-red-700">这一片段的图像没有加载，不能用示意图代替。</p>}
            </figure>
            {!isZjwQuestion ? <figure className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <figcaption className="mb-2 text-xs font-medium text-slate-700">对应原页 · 第 {selected.page_no ?? '未知'} 页</figcaption>
              {selected.page_no !== null && loaded.pageUrls[selected.page_no] ? (
                // eslint-disable-next-line @next/next/no-img-element -- blob from the authenticated API cannot use the image optimizer.
                <img src={loaded.pageUrls[selected.page_no]} alt={`第 ${selected.page_no} 页原页`} className="max-h-80 w-full object-contain" onError={() => noteImageProblem(PAGE_IMAGE_PROBLEM)} />
              ) : <p className="text-sm text-red-700">对应原页没有加载，不能用示意图代替。</p>}
            </figure> : null}
          </div>
          {onSupplement && !isZjwQuestion ? (
            <PartSupplement
              key={selected.part_id}
              part={selected}
              imageUrl={loaded.partUrls[selected.part_id]}
              disabled={supplementDisabled}
              note={supplementNote}
              onSubmit={onSupplement}
            />
          ) : null}
          {onReopenCrop && jobId && !isZjwQuestion ? (
            <section aria-label="退回裁剪" className="rounded-lg border border-amber-200 bg-amber-50 p-3">
              <h3 className="text-sm font-medium text-amber-950">发现裁漏内容</h3>
              <p className="mt-1 text-xs text-amber-900">退回裁剪会作废当前确认材料，已识别的候选必须重新生成：先回第一次裁剪审核重新确认材料，再显式重新识别。这里不会自动重跑 MinerU。</p>
              <button type="button" disabled={reopenDisabled} onClick={() => onReopenCrop(jobId)} className="mt-3 rounded-lg border border-amber-300 bg-white px-3 py-2 text-sm font-medium text-amber-900 disabled:opacity-50">退回裁剪修改</button>
            </section>
          ) : null}
          <details className="rounded-lg border border-slate-200 p-3">
            <summary className="cursor-pointer text-sm text-slate-600">材料详情</summary>
            <div className="mt-3 space-y-4">
              <p className="break-all text-xs text-slate-500">材料：{comparison.bundle_hash}<br />内容：{comparison.content_hash}</p>
              {!isZjwQuestion ? <p className="text-xs text-slate-500">材料修订 v{comparison.region_revision ?? '未知'}</p> : null}
              {comparison.parts.map((part) => <p key={part.part_id} className="text-xs text-slate-500">片段 · {roleLabel(part.role)}：{part.part_id}</p>)}
          {loaded.pdfUrl ? <div className="rounded-lg border border-slate-200 p-3">
            <h3 className="text-sm font-medium text-slate-800">逐题材料 PDF</h3>
            <iframe title="逐题材料 PDF" src={loaded.pdfUrl} className="mt-2 h-72 w-full rounded-md bg-white" />
          </div> : null}
          <div className="space-y-2">
            <h3 className="text-sm font-medium text-slate-800">字段对应片段</h3>
            {fieldGroups.length ? fieldGroups.map((group) => (
              <p key={group.field} className="text-xs text-slate-600">{fieldLabel(group.field)}：{group.partIds.join('、')}</p>
            )) : <p className="text-xs text-slate-500">这份材料没有字段对应关系。</p>}
          </div>
          {loaded.figureAssets.length ? (
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-800">配图资产</h3>
              {loaded.figureAssets.map(({ asset: figure, origin }) => {
                const key = figureAssetKey(figure)
                const url = loaded.figureUrls[key]
                // 补图资产不在确认包里，要写清它来自候选当前 figures，不能冒充已确认材料。
                const label = origin === 'candidate'
                  ? `候选补图 ${shortHash(figure.artifact_id || '')}`
                  : figure.figure_id || '未命名配图'
                return (
                  <figure key={`${origin}-${key}`} className="rounded-lg border border-slate-200 p-2">
                    <figcaption className="text-xs text-slate-600">{label} · 来源片段 {figure.source_part_id || '未知'}</figcaption>
                    {url ? (
                      // eslint-disable-next-line @next/next/no-img-element -- blob from the authenticated API cannot use the image optimizer.
                      <img src={url} alt={figure.figure_id || '配图'} className="mt-2 max-h-40 object-contain" onError={() => noteImageProblem(FIGURE_IMAGE_PROBLEM)} />
                    ) : <p className="mt-2 text-xs text-amber-800">这张配图还没有可核对的图像。</p>}
                  </figure>
                )
              })}
            </div>
          ) : null}
            </div>
          </details>
        </div>
      )}
    </section>
  )
}

function fieldGroupsFor(comparison: SourceComparisonDto): Array<{ field: string; partIds: string[] }> {
  return Object.entries(comparison.field_refs).flatMap(([field, partIds]) => {
    if (!Array.isArray(partIds)) return []
    const ids = partIds.filter((item): item is string => typeof item === 'string' && item.length > 0)
    return ids.length ? [{ field, partIds: ids }] : []
  })
}

/** 按片段 ID 取出选中的来源片段，供材料对照定位使用；取不到时返回 undefined。 */
export function selectedPart(parts: SourceComparisonPartDto[], pickedPartId: string | null): SourceComparisonPartDto | undefined {
  return parts.find((part) => part.part_id === pickedPartId) ?? parts[0]
}

const REOPEN_CROP = '这个范围超出了已确认片段。请回到第一次裁剪审核重开，当前页不会修改原确认包。'

// 图片解码失败要撤销 ready，并且不能因为换一张图片就悄悄恢复；文案和加载器里的解码门禁共用一份。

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
