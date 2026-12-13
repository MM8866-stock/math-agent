'use client'

/** 固定模板 AI 审核配图展示：仅经候选授权接口加载并校验解码，绝不拼接模型 URL。 */

import { useEffect, useMemo, useState } from 'react'
import { isAxiosError } from 'axios'

import { getCandidateFigure, getCandidateSourceFigure, type ReviewContextDto } from '@/lib/api'
import type { AiReviewDisplayItem } from '@/lib/api/ai-review-display'

import {
  extractExclusionCounts,
  extractFigureBindings,
  formatFigureRole,
  resolveCandidateFigureRef,
  type ResolvedCandidateFigure,
} from './aiReviewDisplayModel'
import { probeImageDecodes } from './sourceReview'

function figureLoadError(cause: unknown): string {
  if (isAxiosError(cause)) {
    const status = cause.response?.status
    if (status === 403) return '无读取权限'
    if (status === 404) return '资产不存在'
    return '加载失败'
  }
  return cause instanceof Error && cause.message ? cause.message : '加载失败'
}

export function AuthorizedFigureThumb({
  candidate,
  figureId,
  alt,
  caption,
}: {
  candidate?: ReviewContextDto['candidate'] | null
  figureId: string
  alt: string
  caption?: string
}) {
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState<{ key: string; url: string | null; error: string | null } | null>(null)

  const resolved: ResolvedCandidateFigure | null = useMemo(
    () => resolveCandidateFigureRef(candidate, figureId),
    [candidate, figureId],
  )
  const candidateId = candidate?.id ?? ''
  const expectedKey = candidateId && resolved ? `${candidateId}:${resolved.kind}:${resolved.id}:${attempt}` : null

  useEffect(() => {
    if (!expectedKey || !resolved || !candidateId) return
    const controller = new AbortController()
    let active = true
    let createdUrl: string | null = null

    const load = async () => {
      try {
        const blob = resolved.kind === 'artifact'
          ? await getCandidateFigure(candidateId, resolved.id, controller.signal)
          : await getCandidateSourceFigure(candidateId, resolved.id, controller.signal)
        if (!active || controller.signal.aborted) return
        if (!blob.size) {
          setLoaded({ key: expectedKey, url: null, error: '空图像文件' })
          return
        }
        const url = URL.createObjectURL(blob)
        createdUrl = url
        const decoded = await probeImageDecodes(url)
        if (!active || controller.signal.aborted) return
        if (decoded === 'failed') {
          URL.revokeObjectURL(url)
          createdUrl = null
          setLoaded({ key: expectedKey, url: null, error: '图像解码失败' })
          return
        }
        setLoaded({ key: expectedKey, url, error: null })
      } catch (cause) {
        if (!active || controller.signal.aborted) return
        setLoaded({ key: expectedKey, url: null, error: figureLoadError(cause) })
      }
    }

    void load()
    return () => {
      active = false
      controller.abort()
      if (createdUrl) URL.revokeObjectURL(createdUrl)
    }
  }, [candidateId, expectedKey, resolved])

  const state = expectedKey && loaded?.key === expectedKey ? loaded : null
  const labelText = caption || resolved?.label || ''
  const pageText = resolved?.page ? `第 ${resolved.page} 页` : ''
  const captionText = [labelText, pageText].filter(Boolean).join(' · ')

  return (
    <figure className="flex min-w-0 flex-col items-start gap-1">
      <div className="flex h-16 w-20 items-center justify-center overflow-hidden rounded border border-slate-200 bg-slate-50 text-[11px] text-slate-500">
        {!expectedKey ? (
          <span className="px-1 text-center">资产缺失</span>
        ) : !state ? (
          <span role="status" className="px-1 text-center">加载中…</span>
        ) : state.url ? (
          // eslint-disable-next-line @next/next/no-img-element -- 仅展示经候选授权接口加载并解码的 Blob URL。
          <img src={state.url} alt={alt} className="h-full w-full object-contain bg-white" />
        ) : (
          <div className="flex flex-col items-center gap-0.5 px-1 text-center">
            <span className="text-rose-700">{state.error || '加载失败'}</span>
            <button
              type="button"
              onClick={() => setAttempt((count) => count + 1)}
              className="rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[10px] font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-indigo-600"
            >
              重试
            </button>
          </div>
        )}
      </div>
      {captionText ? (
        <figcaption className="max-w-28 truncate text-[11px] text-slate-600" title={captionText}>
          {captionText}
        </figcaption>
      ) : null}
    </figure>
  )
}

export function DisplayFigureAssignmentView({
  item,
  candidate,
}: {
  item: AiReviewDisplayItem
  candidate?: ReviewContextDto['candidate'] | null
}) {
  const beforeList = useMemo(() => extractFigureBindings(item.before), [item.before])
  const afterList = useMemo(() => extractFigureBindings(item.after), [item.after])

  const changes = useMemo(() => {
    const ids = [...new Set([...beforeList, ...afterList].map((entry) => entry.figure_id))]
    return ids.flatMap((figureId, index) => {
      const prev = beforeList.find((entry) => entry.figure_id === figureId)
      const next = afterList.find((entry) => entry.figure_id === figureId)
      const beforeRole = formatFigureRole(prev)
      const afterRole = formatFigureRole(next)
      if (beforeRole === afterRole) return []
      const ref = resolveCandidateFigureRef(candidate, figureId)
      return [{
        figureId,
        label: ref?.label || `配图 ${index + 1}`,
        beforeRole,
        afterRole,
      }]
    })
  }, [afterList, beforeList, candidate])

  if (!changes.length) {
    return <p className="text-xs text-slate-600">未检测到可展示的配图归属差异，请对照原图核对。</p>
  }

  return (
    <ul aria-label="配图归属变化" className="space-y-2">
      {changes.map((entry) => (
        <li key={entry.figureId} className="flex flex-wrap items-center gap-3 rounded border border-slate-200 bg-white p-2 text-xs">
          <AuthorizedFigureThumb
            candidate={candidate}
            figureId={entry.figureId}
            alt={`${entry.label}缩略图`}
            caption={entry.label}
          />
          <div className="min-w-0 flex-1 space-y-1">
            <p className="font-medium text-slate-800">{entry.label}</p>
            <p className="text-slate-700">
              归属变化：
              <del className="rounded bg-rose-100 px-1 py-0.5 text-rose-950 no-underline">{entry.beforeRole}</del>
              <span aria-hidden="true" className="mx-1.5 text-slate-400">→</span>
              <ins className="rounded bg-emerald-100 px-1 py-0.5 text-emerald-950 no-underline">{entry.afterRole}</ins>
            </p>
          </div>
        </li>
      ))}
    </ul>
  )
}

export function DisplayFigureExclusionView({
  item,
  candidate,
}: {
  item: AiReviewDisplayItem
  candidate?: ReviewContextDto['candidate'] | null
}) {
  const excludedId = item.figure_id
  const keptId = item.kept_figure_id
  const counts = extractExclusionCounts(item)
  const applied = item.outcome === 'applied'

  if (!excludedId || !keptId) {
    return <p className="text-xs text-slate-600">缺少完整的重复图对信息，请对照原图核对。</p>
  }

  const excludedRef = resolveCandidateFigureRef(candidate, excludedId)
  const keptRef = resolveCandidateFigureRef(candidate, keptId)

  return (
    <div className="space-y-2 text-xs">
      {counts ? (
        <p className="text-slate-700">
          有效配图数量：<span className="font-medium text-slate-900">{counts.before} 张</span>
          <span aria-hidden="true" className="mx-1 text-slate-400">→</span>
          <span className="font-medium text-slate-900">{counts.after} 张</span>
        </p>
      ) : null}
      <div aria-label="重复配图对照" className="flex flex-wrap items-center gap-3 rounded border border-slate-200 bg-white p-2">
        <div className="space-y-1">
          <span className={`inline-block rounded px-1.5 py-0.5 text-[11px] font-medium ${applied ? 'bg-rose-50 text-rose-800' : 'bg-amber-50 text-amber-800'}`}>
            {applied ? '已排除图' : '待核对图'}
          </span>
          <AuthorizedFigureThumb
            candidate={candidate}
            figureId={excludedId}
            alt={applied ? '已排除的重复配图' : '待核对的疑似重复配图'}
            caption={excludedRef?.label}
          />
        </div>
        <span aria-hidden="true" className="text-sm text-slate-400">→</span>
        <div className="space-y-1">
          <span className="inline-block rounded bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-800">
            保留图
          </span>
          <AuthorizedFigureThumb
            candidate={candidate}
            figureId={keptId}
            alt="对应的保留配图"
            caption={keptRef?.label}
          />
        </div>
      </div>
    </div>
  )
}
