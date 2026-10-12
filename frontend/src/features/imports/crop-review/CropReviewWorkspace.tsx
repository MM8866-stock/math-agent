// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/CropReviewWorkspace.tsx）。
/**
 * 模块职责：旧版裁剪工作区，负责题框拖拽/缩放、题目与区域编辑和保存确认。
 */

'use client'

import Link from 'next/link'
import { useEffect, useRef, useState } from 'react'
import type { PointerEvent as ReactPointerEvent, ReactNode } from 'react'
import {
  ArrowDown, ArrowLeft, ArrowUp, Check, CheckCircle2, ChevronLeft, ChevronRight,
  CircleAlert, Crop, Grip, Layers2, Plus, RotateCcw, Save, Scissors, Trash2,
} from 'lucide-react'

import { MockPaperArtwork } from './MockPaperArtwork'
import type { CropDraft, CropQuestion, CropRect, CropRegion, RecognitionMode } from './mockData'
import { createManualRegion, manualRegionIds } from './regionDraft'

const MIN_SIZE = 5

/** 工作区顶部的提示条内容：错误或成功。 */
export interface CropNotice {
  kind: 'error' | 'success'
  text: string
}

/** 工作区入参：草稿、页数、原图与页脚回调；真实任务用 previewMode='source' 关闭模拟底图。 */
export interface CropReviewWorkspaceProps {
  draft: CropDraft
  pageCount: number
  reservedRegionIds?: readonly string[]
  /** 真实任务提供每页原图。传入后缺页不再回落模拟试卷。 */
  pageImages?: Record<number, string>
  /** 原页预览失败原因。有条目时不能把该页当成已核对原件。 */
  previewErrors?: Readonly<Record<number, string>>
  /**
   * source：真实原页。即使还没传入 pageImages，也不显示模拟试卷。
   * 缺省且未传 pageImages 时才允许演示图。
   */
  previewMode?: 'mock' | 'source'
  title: string
  subtitle: string
  badge?: string
  footerNote: string
  notice: CropNotice | null
  dirty: boolean
  confirmed: boolean
  busy?: boolean
  locked?: boolean
  modeLocked?: boolean
  onDraftChange: (draft: CropDraft) => void
  onPageChange?: (page: number) => void
  onRequestPage?: (page: number) => void
  onSave: () => void
  onConfirm: () => void
  onReset: () => void
  resetLabel?: string
  extraFooter?: ReactNode
}

/** 渲染裁剪工作区：左侧原页画布加右侧题目/区域编辑与页脚操作。 */
export function CropReviewWorkspace({
  draft,
  pageCount,
  reservedRegionIds = [],
  pageImages,
  previewErrors,
  previewMode = 'mock',
  title,
  subtitle,
  badge,
  footerNote,
  notice,
  dirty,
  confirmed,
  busy = false,
  locked = false,
  modeLocked = false,
  onDraftChange,
  onPageChange,
  onRequestPage,
  onSave,
  onConfirm,
  onReset,
  resetLabel = '恢复模型建议',
  extraFooter,
}: CropReviewWorkspaceProps) {
  const [pickedPage, setPickedPage] = useState<number | null>(null)
  const [questionId, setQuestionId] = useState('')
  const [regionId, setRegionId] = useState('')
  const [aspects, setAspects] = useState<Record<number, number>>({})
  const drag = useRef<DragState | null>(null)
  const sheet = useRef<HTMLDivElement | null>(null)
  const askedPages = useRef(new Set<number>())

  const questions = draft.questions
  const selectedIndex = Math.max(questions.findIndex((question) => question.id === questionId), 0)
  const selected = questions.find((question) => question.id === questionId) ?? questions[0]
  const selectedRegion = selected?.regions.find((region) => region.id === regionId) ?? selected?.regions[0]
  const page = pickedPage ?? selectedRegion?.page ?? 1
  const aspectFor = (pageNo: number) => aspects[pageNo] ?? 3 / 4
  const aspect = aspectFor(page)
  const selectedPages = selected ? [...new Set(selected.regions.map((region) => region.page))].sort((a, b) => a - b) : []
  const warningCount = questions.filter((question) => question.confidence < 0.85 && !question.reviewed).length
  const pageRegions = questions.flatMap((question, index) =>
    question.regions.filter((region) => region.page === page).map((region) => ({ region, question, index })),
  )
  // 预先量出每页宽高比，右侧裁切预览才能按真实页面比例对齐。
  useEffect(() => {
    if (!pageImages) return
    let cancelled = false
    Object.entries(pageImages).forEach(([key, url]) => {
      const pageNo = Number(key)
      const probe = new window.Image()
      probe.onload = () => {
        if (cancelled || probe.naturalWidth <= 0 || probe.naturalHeight <= 0) return
        setAspects((previous) => (
          previous[pageNo] ? previous : { ...previous, [pageNo]: probe.naturalWidth / probe.naturalHeight }
        ))
      }
      probe.src = url
    })
    return () => {
      cancelled = true
    }
  }, [pageImages])
  const allowMock = previewMode !== 'source' && pageImages === undefined
  const selectedPageKey = selected?.regions.map((region) => `${region.page}`).join(',') ?? ''
  const failedPages = allowMock ? [] : failedPreviewPages(previewErrors)
  const previewBlocked = failedPages.length > 0
  useEffect(() => {
    if (allowMock) return
    onPageChange?.(page)
    const needed = [page, ...selectedPageKey.split(',').filter(Boolean).map(Number)]
    needed.forEach((item) => {
      if (!Number.isInteger(item) || item < 1 || askedPages.current.has(item)) return
      askedPages.current.add(item)
      onRequestPage?.(item)
    })
  }, [allowMock, page, selectedPageKey, onPageChange, onRequestPage])

  function retryPage(pageNo: number) {
    askedPages.current.delete(pageNo)
    onRequestPage?.(pageNo)
  }

  function changeDraft(updater: (previous: CropDraft) => CropDraft) {
    if (locked) return
    onDraftChange(updater(draft))
  }

  function selectQuestion(question: CropQuestion) {
    setQuestionId(question.id)
    setRegionId(question.regions[0].id)
    setPickedPage(null)
  }

  function selectPage(nextPage: number) {
    const target = Math.min(Math.max(nextPage, 1), pageCount)
    setPickedPage(target)
    const firstOnPage = questions.find((question) => question.regions.some((region) => region.page === target))
    if (firstOnPage) {
      setQuestionId(firstOnPage.id)
      const region = firstOnPage.regions.find((part) => part.page === target)
      if (region) setRegionId(region.id)
    }
  }

  function updateRegion(targetId: string, rect: CropRect) {
    const normalized = normalizeRect(rect)
    changeDraft((previous) => ({
      ...previous,
      questions: previous.questions.map((question) => ({
        ...question,
        regions: question.regions.map((region) => (region.id === targetId ? { ...region, ...normalized } : region)),
      })),
    }))
  }

  function startDrag(event: ReactPointerEvent<HTMLElement>, region: CropRegion, mode: DragState['mode']) {
    if (locked) return
    event.preventDefault()
    event.stopPropagation()
    setQuestionId(questions.find((question) => question.regions.some((part) => part.id === region.id))?.id ?? questionId)
    setRegionId(region.id)
    drag.current = { regionId: region.id, mode, startX: event.clientX, startY: event.clientY, rect: region }
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  function moveDrag(event: ReactPointerEvent<HTMLElement>) {
    if (!drag.current || !sheet.current) return
    const bounds = sheet.current.getBoundingClientRect()
    const dx = ((event.clientX - drag.current.startX) / bounds.width) * 100
    const dy = ((event.clientY - drag.current.startY) / bounds.height) * 100
    const start = drag.current.rect
    updateRegion(
      drag.current.regionId,
      drag.current.mode === 'move'
        ? { ...start, x: clamp(start.x + dx, 0, 100 - start.width), y: clamp(start.y + dy, 0, 100 - start.height) }
        : { ...start, width: clamp(start.width + dx, MIN_SIZE, 100 - start.x), height: clamp(start.height + dy, MIN_SIZE, 100 - start.y) },
    )
  }

  function addRegion(asQuestion: boolean) {
    const lastBottom = Math.max(8, ...pageRegions.map(({ region }) => region.y + region.height + 3))
    const existingIds = [...reservedRegionIds, ...manualRegionIds(draft)]
    const region = createManualRegion({
      page,
      x: 8,
      y: lastBottom <= 72 ? lastBottom : 12,
      width: 84,
      height: 18,
    }, existingIds)
    if (asQuestion) {
      const question: CropQuestion = {
        id: freshId('q'),
        label: '新题目',
        note: '待分类',
        confidence: 1,
        reviewed: true,
        regions: [region],
      }
      changeDraft((previous) => ({ ...previous, questions: [...previous.questions, question] }))
      setQuestionId(question.id)
    } else if (selected) {
      changeDraft((previous) => ({
        ...previous,
        questions: previous.questions.map((question) =>
          question.id === selected.id ? { ...question, regions: [...question.regions, region] } : question,
        ),
      }))
    }
    setRegionId(region.id)
  }

  function splitQuestion() {
    const current = selectedRegion
    if (!selected || !current) return
    if (selected.regions.length === 1 && current.height < MIN_SIZE * 2) return
    const newQuestionId = freshId('q')
    const hasSeveral = selected.regions.length > 1
    const half = Math.max(MIN_SIZE, Math.floor(current.height / 2))
    const existingIds = [...reservedRegionIds, ...manualRegionIds(draft)]
    const manual = hasSeveral
      ? null
      : createManualRegion({
          page: current.page,
          x: current.x,
          y: current.y + half,
          width: current.width,
          height: current.height - half,
        }, existingIds)
    changeDraft((previous) => {
      const index = previous.questions.findIndex((question) => question.id === selected.id)
      if (index < 0) return previous
      const source = previous.questions[index]
      const several = source.regions.length > 1
      const upper = { ...current, height: half }
      const remaining = several
        ? source.regions.filter((region) => region.id !== current.id)
        : source.regions.map((region) => (region.id === current.id ? upper : region))
      const next = [...previous.questions]
      next[index] = { ...source, regions: remaining }
      next.splice(index + 1, 0, {
        id: newQuestionId,
        label: `${source.label}（拆分）`,
        note: source.note,
        confidence: source.confidence,
        reviewed: false,
        regions: [several ? current : (manual ?? current)],
      })
      return { ...previous, questions: next }
    })
    setQuestionId(newQuestionId)
    setRegionId(hasSeveral ? current.id : (manual?.id ?? current.id))
  }

  function mergeNext() {
    if (!selected || selectedIndex >= questions.length - 1) return
    const next = questions[selectedIndex + 1]
    changeDraft((previous) => ({
      ...previous,
      questions: previous.questions
        .map((question) =>
          question.id === selected.id
            ? {
                ...question,
                label: `${question.label} + ${next.label}`,
                regions: [...question.regions, ...next.regions],
                confidence: Math.min(question.confidence, next.confidence),
                reviewed: question.reviewed && next.reviewed,
              }
            : question,
        )
        .filter((question) => question.id !== next.id),
    }))
  }

  function moveQuestion(direction: -1 | 1) {
    const target = selectedIndex + direction
    if (!selected || target < 0 || target >= questions.length) return
    changeDraft((previous) => {
      const next = [...previous.questions]
      ;[next[selectedIndex], next[target]] = [next[target], next[selectedIndex]]
      return { ...previous, questions: next }
    })
  }

  function deleteRegion() {
    if (!selected || !selectedRegion) return
    if (questions.length === 1 && selected.regions.length === 1) return
    const remainingQuestions = questions.flatMap((question) => {
      if (question.id !== selected.id) return [question]
      const regions = question.regions.filter((region) => region.id !== selectedRegion.id)
      return regions.length > 0 ? [{ ...question, regions }] : []
    })
    changeDraft((previous) => ({ ...previous, questions: remainingQuestions }))
    const next = remainingQuestions.find((question) => question.id === selected.id) ?? remainingQuestions[0]
    if (next) selectQuestion(next)
  }

  const pageImage = pageImages?.[page]

  return (
    <main className="mx-auto max-w-[1580px] space-y-5 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link href="/imports" className="inline-flex items-center gap-1 text-sm text-slate-500 hover:text-blue-700">
            <ArrowLeft className="size-4" aria-hidden="true" />返回导入中心
          </Link>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <h1 className="text-3xl font-semibold tracking-tight text-slate-950">{title}</h1>
            {badge ? <span className="rounded-full bg-blue-100 px-3 py-1 text-xs font-semibold text-blue-700">{badge}</span> : null}
          </div>
          <p className="mt-2 text-sm text-slate-600">{subtitle}</p>
        </div>
        <span className={`rounded-full px-3 py-1.5 text-xs font-semibold ${confirmed ? 'bg-emerald-100 text-emerald-700' : dirty ? 'bg-amber-100 text-amber-700' : 'bg-slate-100 text-slate-600'}`}>
          {confirmed ? '已确认裁剪' : dirty ? '有未保存修改' : '待确认裁剪'}
        </span>
      </header>

      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs text-slate-500">
        <span className="font-semibold text-emerald-700">1 上传文件 ✓</span><ChevronRight className="size-3" aria-hidden="true" />
        <span className="font-semibold text-blue-700">2 裁剪校对</span><ChevronRight className="size-3" aria-hidden="true" />
        <span>3 解析识别</span><ChevronRight className="size-3" aria-hidden="true" /><span>4 审核入库</span>
      </div>

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(380px,0.9fr)] 2xl:grid-cols-[96px_minmax(0,1fr)_minmax(500px,560px)]">
        <nav aria-label="试卷页码" className="flex gap-2 overflow-x-auto rounded-xl border border-slate-200 bg-white p-3 xl:col-span-2 2xl:col-span-1 2xl:flex-col 2xl:overflow-visible">
          {Array.from({ length: pageCount }, (_, index) => index + 1).map((item) => (
            <button
              key={item}
              type="button"
              aria-pressed={page === item}
              onClick={() => selectPage(item)}
              className={`min-w-18 rounded-lg border p-2 text-center text-xs transition-colors ${page === item ? 'border-blue-500 bg-blue-50 text-blue-700' : 'border-slate-200 text-slate-500 hover:border-slate-400'}`}
            >
              {pageImages?.[item] ? (
                // eslint-disable-next-line @next/next/no-img-element -- 页码缩略图来自鉴权接口返回的 blob URL，无法交给图片优化器。
                <img src={pageImages[item]} alt="" className="mx-auto mb-1 h-13 w-10 rounded-sm border border-slate-200 object-cover shadow-sm" />
              ) : allowMock ? (
                <span className="mx-auto mb-1 block h-13 w-10 rounded-sm border border-slate-200 bg-[#fffefa] p-2 shadow-sm">
                  <span className="block h-0.5 bg-slate-300" /><span className="mt-2 block h-0.5 bg-slate-200" /><span className="mt-2 block h-0.5 bg-slate-200" />
                </span>
              ) : (
                <span className={`mx-auto mb-1 flex h-13 w-10 items-center justify-center rounded-sm border text-[10px] ${previewErrors?.[item] ? 'border-red-200 bg-red-50 text-red-700' : 'border-slate-200 bg-slate-50 text-slate-400'}`}>
                  {previewErrors?.[item] ? '失败' : '未加载'}
                </span>
              )}
              第 {item} 页
              <span className="block text-[10px]">{questions.flatMap((question) => question.regions).filter((region) => region.page === item).length} 区域</span>
            </button>
          ))}
        </nav>

        <section className="min-w-0 overflow-hidden rounded-xl border border-slate-200 bg-white" aria-label="试卷页面与裁剪框">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-3">
            <div>
              <h2 className="font-semibold text-slate-900">原始页面 · 第 {page} 页</h2>
              <p className="text-xs text-slate-500">拖动题目框调整位置，拖动右下角调整大小</p>
            </div>
            <div className="flex items-center gap-1">
              <button type="button" onClick={() => selectPage(page - 1)} disabled={page === 1} aria-label="上一页" className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 disabled:opacity-40"><ChevronLeft className="size-4" /></button>
              <span className="min-w-12 text-center text-sm text-slate-600">{page}/{pageCount}</span>
              <button type="button" onClick={() => selectPage(page + 1)} disabled={page === pageCount} aria-label="下一页" className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 disabled:opacity-40"><ChevronRight className="size-4" /></button>
            </div>
          </div>
          <div className="bg-slate-100 p-3 sm:p-5">
            <div ref={sheet} className="relative mx-auto w-full max-w-[560px] overflow-hidden border border-slate-300 bg-white shadow-lg" style={{ aspectRatio: String(aspect) }}>
              {pageImage ? (
                // eslint-disable-next-line @next/next/no-img-element -- 原页图像来自鉴权接口返回的 blob URL，无法交给图片优化器。
                <img
                  src={pageImage}
                  alt={`第 ${page} 页原页`}
                  draggable={false}
                  onLoad={(event) => {
                    const { naturalWidth, naturalHeight } = event.currentTarget
                    if (naturalWidth > 0 && naturalHeight > 0) setAspects((previous) => ({ ...previous, [page]: naturalWidth / naturalHeight }))
                  }}
                  className="absolute inset-0 size-full object-contain"
                />
              ) : allowMock ? (
                <MockPaperArtwork page={page} className="absolute inset-0 size-full" />
              ) : (
                <SourcePagePlaceholder page={page} error={previewErrors?.[page]} onRetry={() => retryPage(page)} />
              )}
              {pageRegions.map(({ region, question, index }) => {
                const active = region.id === selectedRegion?.id
                const warning = question.confidence < 0.85 && !question.reviewed
                return (
                  <div
                    key={region.id}
                    role="button"
                    tabIndex={0}
                    aria-label={`第 ${index + 1} 题裁剪区域，拖动可移动`}
                    aria-pressed={active}
                    onClick={() => { setQuestionId(question.id); setRegionId(region.id) }}
                    onKeyDown={(event) => {
                      if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return
                      event.preventDefault()
                      setQuestionId(question.id)
                      setRegionId(region.id)
                      const step = event.shiftKey ? 1 : 0.5
                      updateRegion(region.id, {
                        ...region,
                        x: region.x + (event.key === 'ArrowLeft' ? -step : event.key === 'ArrowRight' ? step : 0),
                        y: region.y + (event.key === 'ArrowUp' ? -step : event.key === 'ArrowDown' ? step : 0),
                      })
                    }}
                    onPointerDown={(event) => startDrag(event, region, 'move')}
                    onPointerMove={moveDrag}
                    onPointerUp={() => { drag.current = null }}
                    onPointerCancel={() => { drag.current = null }}
                    className={`absolute touch-none rounded border-2 outline-none focus-visible:ring-2 focus-visible:ring-blue-500 ${locked ? 'cursor-default' : 'cursor-move'} ${active ? 'z-10 border-blue-600 bg-blue-500/10' : warning ? 'border-dashed border-amber-600 bg-amber-400/10' : 'border-slate-500/80 bg-slate-500/5'}`}
                    style={{ left: `${region.x}%`, top: `${region.y}%`, width: `${region.width}%`, height: `${region.height}%` }}
                  >
                    <span className={`absolute -top-5 left-0 rounded-t px-2 py-0.5 text-[10px] font-semibold text-white ${warning ? 'bg-amber-600' : active ? 'bg-blue-600' : 'bg-slate-500'}`}>
                      第 {index + 1} 题{question.regions.length > 1 ? ` · 片段 ${question.regions.findIndex((item) => item.id === region.id) + 1}` : ''}
                    </span>
                    {active && !locked ? (
                      <button type="button" aria-label="拖动调整裁剪框大小" onPointerDown={(event) => startDrag(event, region, 'resize')} className="absolute -right-2 -bottom-2 flex size-5 cursor-nwse-resize touch-none items-center justify-center rounded-sm border border-blue-700 bg-white text-blue-700 shadow">
                        <Grip className="size-3" aria-hidden="true" />
                      </button>
                    ) : null}
                  </div>
                )
              })}
            </div>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 px-4 py-3 text-xs text-slate-500">
            <span>坐标按页宽和页高百分比保存</span><span>{pageRegions.length} 个裁剪区域</span>
          </div>
        </section>

        <aside className="min-w-0 overflow-hidden rounded-xl border border-slate-200 bg-white" aria-label="题目裁剪预览与操作">
          <div className="border-b border-slate-200 px-4 py-3">
            <h2 className="font-semibold text-slate-900">逐题预览</h2>
            <p className="mt-1 text-xs text-slate-500">选择题目，核对边界和识别路径</p>
          </div>
          <div className="flex gap-1 overflow-x-auto border-b border-slate-100 p-3" role="group" aria-label="选择题目">
            {questions.map((question, index) => (
              <button
                key={question.id}
                type="button"
                aria-pressed={question.id === selected?.id}
                onClick={() => selectQuestion(question)}
                className={`min-w-9 rounded-md border px-2 py-1 text-xs font-medium ${question.id === selected?.id ? 'border-blue-500 bg-blue-50 text-blue-700' : 'border-slate-200 text-slate-500 hover:bg-slate-50'}`}
              >
                {index + 1}{question.confidence < 0.85 && !question.reviewed ? ' ⚠' : new Set(question.regions.map((region) => region.page)).size > 1 ? ' 跨页' : ''}
              </button>
            ))}
          </div>
          {selected ? (
            <div className="space-y-4 p-4">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h3 className="font-semibold text-slate-900">第 {selectedIndex + 1} 题 · {selected.label}</h3>
                  <p className="mt-0.5 text-xs text-slate-500">{selected.note} · {selected.regions.length} 个片段{selectedPages.length > 1 ? ` · 跨第 ${selectedPages.join('、')} 页` : ''}</p>
                </div>
                <span className={`rounded-full px-2 py-1 text-[11px] font-semibold ${selected.confidence < 0.85 ? 'bg-amber-100 text-amber-700' : 'bg-emerald-100 text-emerald-700'}`}>{Math.round(selected.confidence * 100)}% 置信度</span>
              </div>
              <div className="space-y-2">
                {selected.regions.map((region, index) => (
                  <button
                    key={region.id}
                    type="button"
                    onClick={() => { setRegionId(region.id); setPickedPage(region.page) }}
                    aria-pressed={region.id === selectedRegion?.id}
                    className={`w-full rounded-lg border p-2 text-left text-xs ${region.id === selectedRegion?.id ? 'border-blue-400 bg-blue-50 text-blue-700' : 'border-slate-200 text-slate-600'}`}
                  >
                    片段 {index + 1} · 第 {region.page} 页 · {Math.round(region.width)}% × {Math.round(region.height)}%
                  </button>
                ))}
              </div>
              <div className="overflow-hidden rounded-lg border border-slate-200 bg-slate-100 p-3">
                <div className="mb-2 flex items-center justify-between text-xs text-slate-500"><span>实时裁剪预览 · 按片段顺序</span><Crop className="size-4" aria-hidden="true" /></div>
                {selectedPages.length > 1 ? <p className="mb-3 text-xs text-blue-700">同一道题跨 {selectedPages.length} 页；点击上方片段可跳到对应原页调整边界。</p> : null}
                <div className="space-y-3">
                  {selected.regions.map((region, index) => (
                    <div key={region.id} className={`rounded-lg border bg-white p-2 ${region.id === selectedRegion?.id ? 'border-blue-400' : 'border-slate-200'}`}>
                      <div className="mb-2 text-xs font-medium text-slate-600">片段 {index + 1} · 第 {region.page} 页{index > 0 && region.page !== selected.regions[index - 1].page ? '（续页）' : ''}</div>
                      {pageImages?.[region.page] ? (
                        <div className="relative mx-auto w-full overflow-hidden border border-slate-200 bg-white shadow-sm" style={{ aspectRatio: `${region.width * aspectFor(region.page)} / ${region.height}` }}>
                          {/* eslint-disable-next-line @next/next/no-img-element -- 裁切预览复用鉴权接口返回的 blob URL，无法交给图片优化器。 */}
                          <img
                            src={pageImages[region.page]}
                            alt=""
                            draggable={false}
                            className="absolute max-w-none"
                            style={{ width: `${10000 / region.width}%`, left: `${(-region.x / region.width) * 100}%`, top: `${(-region.y / region.height) * 100}%` }}
                          />
                        </div>
                      ) : allowMock ? (
                        <MockPaperArtwork page={region.page} viewBox={`${region.x * 6} ${region.y * 8} ${region.width * 6} ${region.height * 8}`} className="mx-auto w-full border border-slate-200 bg-white shadow-sm" />
                      ) : region.page === page ? (
                        <p className="rounded-md bg-slate-50 px-3 py-4 text-center text-xs text-slate-600">
                          {previewErrors?.[region.page]
                            ? `第 ${region.page} 页原页加载失败，不能用示意图代替这一片段。`
                            : `正在加载第 ${region.page} 页原页…`}
                        </p>
                      ) : (
                        <SourcePagePlaceholder page={region.page} error={previewErrors?.[region.page]} onRetry={() => retryPage(region.page)} compact />
                      )}
                    </div>
                  ))}
                </div>
              </div>
              {selected.confidence < 0.85 ? (
                <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                  <div className="flex items-center gap-1 font-semibold"><CircleAlert className="size-4" aria-hidden="true" />低置信度，请检查图形边缘</div>
                  <label className="mt-2 flex cursor-pointer items-start gap-2">
                    <input
                      type="checkbox"
                      checked={selected.reviewed}
                      onChange={(event) => changeDraft((previous) => ({
                        ...previous,
                        questions: previous.questions.map((question) => question.id === selected.id ? { ...question, reviewed: event.target.checked } : question),
                      }))}
                      className="mt-0.5 accent-amber-700"
                    />
                    <span>已核对本题所有裁剪区域</span>
                  </label>
                </div>
              ) : null}
              <fieldset className="space-y-2" disabled={modeLocked}>
                <legend className="text-xs font-semibold text-slate-700">后续识别路径{modeLocked ? '（任务创建时已冻结）' : ''}</legend>
                {([
                  { value: 'vision', title: '裁剪图片 → 视觉 LLM', note: '直接识别图片中的题目' },
                  { value: 'mineru', title: '裁剪文档 → MinerU → LLM', note: '先解析版面，再识别题目' },
                ] as const).map((option) => (
                  <label key={option.value} className="flex cursor-pointer items-start gap-2 rounded-lg border border-slate-200 p-2 text-xs">
                    <input
                      type="radio"
                      name="recognition-mode"
                      value={option.value}
                      checked={draft.mode === option.value}
                      disabled={modeLocked}
                      onChange={() => changeDraft((previous) => ({ ...previous, mode: option.value as RecognitionMode }))}
                      className="mt-0.5 accent-blue-600"
                    />
                    <span><strong className="block text-slate-800">{option.title}</strong><span className="text-slate-500">{option.note}</span></span>
                  </label>
                ))}
                {modeLocked ? <p className="text-[11px] text-slate-500">识别路径已随任务冻结；要改用另一条路径，请创建重新处理任务。</p> : null}
              </fieldset>
              <div className="grid grid-cols-2 gap-2 border-t border-slate-100 pt-3">
                <button type="button" onClick={() => addRegion(true)} disabled={locked} className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-300 px-2 py-2 text-xs font-medium hover:bg-slate-50 disabled:opacity-40"><Plus className="size-3.5" aria-hidden="true" />新建题目</button>
                <button type="button" onClick={() => addRegion(false)} disabled={locked} className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-300 px-2 py-2 text-xs font-medium hover:bg-slate-50 disabled:opacity-40"><Layers2 className="size-3.5" aria-hidden="true" />添加片段</button>
                <button type="button" onClick={splitQuestion} disabled={locked || (selected.regions.length === 1 && (selectedRegion?.height ?? 0) < MIN_SIZE * 2)} className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-300 px-2 py-2 text-xs font-medium hover:bg-slate-50 disabled:opacity-40"><Scissors className="size-3.5" aria-hidden="true" />拆成两题</button>
                <button type="button" onClick={mergeNext} disabled={locked || selectedIndex === questions.length - 1} className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-300 px-2 py-2 text-xs font-medium hover:bg-slate-50 disabled:opacity-40"><Layers2 className="size-3.5" aria-hidden="true" />与下一题合并</button>
                <button type="button" onClick={() => moveQuestion(-1)} disabled={locked || selectedIndex === 0} className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-300 px-2 py-2 text-xs font-medium hover:bg-slate-50 disabled:opacity-40"><ArrowUp className="size-3.5" aria-hidden="true" />上移题序</button>
                <button type="button" onClick={() => moveQuestion(1)} disabled={locked || selectedIndex === questions.length - 1} className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-300 px-2 py-2 text-xs font-medium hover:bg-slate-50 disabled:opacity-40"><ArrowDown className="size-3.5" aria-hidden="true" />下移题序</button>
              </div>
              {selectedRegion ? (
                <div className="grid grid-cols-4 gap-2">
                  {(['x', 'y', 'width', 'height'] as const).map((field) => (
                    <label key={field} className="text-[11px] text-slate-500">
                      {field === 'x' ? '左' : field === 'y' ? '上' : field === 'width' ? '宽' : '高'} %
                      <input
                        type="number"
                        min="0"
                        max="100"
                        step="0.1"
                        disabled={locked}
                        value={selectedRegion[field]}
                        onChange={(event) => {
                          const value = Number(event.target.value)
                          if (Number.isFinite(value)) updateRegion(selectedRegion.id, { ...selectedRegion, [field]: value })
                        }}
                        className="mt-1 w-full rounded-md border border-slate-300 px-2 py-1.5 text-xs text-slate-800 disabled:opacity-50"
                      />
                    </label>
                  ))}
                </div>
              ) : null}
              <button type="button" onClick={deleteRegion} disabled={locked || (questions.length === 1 && selected.regions.length === 1)} className="inline-flex items-center gap-1 text-xs text-red-600 hover:text-red-700 disabled:opacity-40"><Trash2 className="size-3.5" aria-hidden="true" />删除当前区域</button>
            </div>
          ) : (
            <p className="p-4 text-sm text-slate-500">这份任务没有可校对的裁剪区域。</p>
          )}
        </aside>
      </div>

      <footer className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4">
        <div className="text-xs text-slate-500">
          <p>{warningCount > 0 ? `还有 ${warningCount} 道低置信度题目待核对。` : '所有低置信度题目已核对。'}{dirty ? ' 当前修改尚未保存。' : ''}</p>
          <p className="mt-1">{footerNote}</p>
          {extraFooter}
        </div>
        {previewBlocked ? (
          <p role="alert" className="w-full rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700">
            第 {failedPages.join('、')} 页原页预览加载失败，不能据此确认裁剪。请重试加载后再确认。
          </p>
        ) : null}
        <div className="flex flex-wrap gap-2">
          <button type="button" onClick={onReset} disabled={busy} className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-600 hover:bg-slate-50 disabled:opacity-40"><RotateCcw className="size-4" aria-hidden="true" />{resetLabel}</button>
          <button type="button" onClick={onSave} disabled={busy || locked} className="inline-flex items-center gap-1 rounded-lg border border-blue-300 bg-blue-50 px-3 py-2 text-sm font-medium text-blue-700 hover:bg-blue-100 disabled:opacity-40"><Save className="size-4" aria-hidden="true" />保存修订</button>
          <button type="button" onClick={() => { if (!previewBlocked) onConfirm() }} disabled={busy || locked || dirty || warningCount > 0 || confirmed} className="inline-flex items-center gap-1 rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40">{confirmed ? <CheckCircle2 className="size-4" aria-hidden="true" /> : <Check className="size-4" aria-hidden="true" />}{confirmed ? '已确认' : '确认裁剪结果'}</button>
        </div>
        {notice ? <p role={notice.kind === 'error' ? 'alert' : 'status'} className={`w-full rounded-lg px-3 py-2 text-xs ${notice.kind === 'error' ? 'bg-red-50 text-red-700' : 'bg-emerald-50 text-emerald-700'}`}>{notice.text}</p> : null}
      </footer>
    </main>
  )
}

interface DragState {
  regionId: string
  mode: 'move' | 'resize'
  startX: number
  startY: number
  rect: CropRegion
}

function clamp(value: number, low: number, high: number) {
  return Math.min(Math.max(value, low), high)
}

function normalizeRect(rect: CropRect): CropRect {
  const x = clamp(rect.x, 0, 100 - MIN_SIZE)
  const y = clamp(rect.y, 0, 100 - MIN_SIZE)
  return {
    x: Math.round(x * 10) / 10,
    y: Math.round(y * 10) / 10,
    width: Math.round(clamp(rect.width, MIN_SIZE, 100 - x) * 10) / 10,
    height: Math.round(clamp(rect.height, MIN_SIZE, 100 - y) * 10) / 10,
  }
}

function freshId(prefix: string) {
  return `${prefix}-${Math.random().toString(36).slice(2, 9)}`
}

function failedPreviewPages(errors: Readonly<Record<number, string>> | undefined): number[] {
  if (!errors) return []
  return Object.entries(errors)
    .filter(([, message]) => message.trim().length > 0)
    .map(([item]) => Number(item))
    .filter((item) => Number.isInteger(item))
    .sort((left, right) => left - right)
}

function SourcePagePlaceholder({
  page,
  error,
  onRetry,
  compact = false,
}: {
  page: number
  error?: string
  onRetry: () => void
  compact?: boolean
}) {
  const frame = compact
    ? 'relative min-h-24'
    : 'absolute inset-0'
  if (error) {
    return (
      <div role="alert" className={`${frame} flex flex-col items-center justify-center gap-2 bg-white p-4 text-center text-sm text-red-700`}>
        <p>第 {page} 页原页加载失败，不能用示意图代替原件。</p>
        <p>{error}</p>
        <button type="button" onClick={onRetry} className="rounded-lg border border-red-300 bg-white px-3 py-1.5 text-xs font-medium text-red-700 hover:bg-red-50">
          重试加载第 {page} 页
        </button>
      </div>
    )
  }
  return (
    <div role="status" className={`${frame} flex items-center justify-center bg-white p-4 text-center text-sm text-slate-600`}>
      正在加载第 {page} 页原页…
    </div>
  )
}
