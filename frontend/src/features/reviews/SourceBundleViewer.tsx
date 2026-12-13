// 模块职责：前端业务功能模块（frontend/src/features/reviews/SourceBundleViewer.tsx）。
/**
 * 模块职责：确认材料包的来源对照视图，含材料解码校验与补图/退回裁剪入口。
 */

'use client'

import { useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react'

import type { SolutionFigureRect, SourceComparisonPartDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import type { AiReviewSourceLocateResult } from './aiReviewDisplayModel'
import { MineruReuseStatus } from './MineruReuseStatus'
import { SourcePdfPreview } from './SourcePdfPreview'
import { savedSolutionFigureRects, SolutionFigureEditor, type SolutionFigureRefresh } from './SolutionFigureEditor'
import { sourceMaterialCacheGeneration, subscribeSourceMaterialInvalidation } from './sourceMaterialCache'
import {
  candidateFigureAssets,
  loadSourceMaterials,
  materialSignature,
  pageRectFromImageBox,
  partRect,
  PART_IMAGE_PROBLEM,
  rectWithinPart,
  refreshSourceMaterials,
  roleLabel,
  solutionFigureReviewMessage,
  sourceJobId,
  sourceStateLabel,
  type CandidateFigureSource,
  type LoadedSourceMaterials,
  type SourceMaterialsPreview,
} from './sourceReview'

/** 材料可审状态：是否就绪、绑定的版本与哈希，以及不就绪的原因。 */
export interface SourceReadiness {
  ready: boolean
  version: number | null
  bundleHash: string | null
  contentHash: string | null
  reason: string | null
}

/** 仅供工作台衔接同一次自动保存/批准；不改变公开 readiness，也不移交 URL 或缓存授权。 */
export interface SourceMaterialVerification {
  candidateId: string
  bundleHash: string
  contentHash: string
  version: number
  generation: number
  signature: string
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
  /** 工作台保存后可能只变版本；仍须重新获取 comparison，不把旧 ready 重标为新版本。 */
  candidateVersion?: number
  problems?: readonly string[]
  /** 候选当前的补图资产（候选 DTO 的 figures），确认包里没有这些图。 */
  figures?: unknown
  /** 候选的 split_evidence，用来读取补图后的 figure_refs。 */
  evidence?: unknown
  onReadiness?: (readiness: SourceReadiness) => void
  onMaterialVerification?: (verification: SourceMaterialVerification | null) => void
  onSupplement?: (request: SupplementRequest) => void
  supplementDisabled?: boolean
  supplementNote?: string | null
  onSaveSolutionFigures?: (partId: string, imageSha: string, rects: SolutionFigureRect[], reason: string, confirmFewer: boolean) => Promise<boolean>
  onRefreshSolutionFigures?: (partId: string, imageSha: string, version: number) => Promise<SolutionFigureRefresh>
  solutionFiguresDisabled?: boolean
  /** 发现裁漏内容时的退回入口；旧候选没有确认材料和裁剪任务，调用方不传。 */
  onReopenCrop?: (jobId: string) => void
  reopenDisabled?: boolean
  onReparse?: () => void
  reparseDisabled?: boolean
  regenerationStatus?: string | null
  regenerationError?: string | null
  locateRef?: MutableRefObject<((partIds: string[]) => AiReviewSourceLocateResult) | null>
}

/** 一次成功加载的材料，连同它对应的材料身份与已核对的摘要。 */
interface LoadedState {
  /** 材料身份（不含内容摘要）：候选、材料包、问题与候选补图。 */
  materialKey: string
  /** 加载与发布必须处于同一缓存清理代次。 */
  generation: number
  /** 加载时核对过的候选 id 与两份摘要。 */
  expected: { candidateId: string; bundleHash: string; contentHash: string }
  bundle: LoadedSourceMaterials
  urls: string[]
}

interface PreviewState {
  materialKey: string
  generation: number
  expected: LoadedState['expected']
  preview: SourceMaterialsPreview
  urls: string[]
}

/** 清空原批次的所有权列表，取消与迟到收尾走到同一列表时也只释放一次。 */
function releaseMaterialUrls(urls: string[]): void {
  urls.splice(0).forEach((url) => URL.revokeObjectURL(url))
}

/** 渲染确认材料对照：逐题材料、解码校验结果与补图/退回裁剪入口。 */
export function SourceBundleViewer({
  candidateId,
  bundleHash,
  contentHash,
  candidateVersion,
  problems = [],
  figures,
  evidence,
  onReadiness,
  onMaterialVerification,
  onSupplement,
  supplementDisabled = false,
  supplementNote = null,
  onSaveSolutionFigures,
  onRefreshSolutionFigures,
  solutionFiguresDisabled = false,
  onReopenCrop,
  reopenDisabled = false,
  onReparse,
  reparseDisabled,
  regenerationStatus,
  regenerationError,
  locateRef,
}: SourceBundleViewerProps) {
  const sectionRef = useRef<HTMLElement>(null)
  const highlightTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [highlighted, setHighlighted] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [failureState, setFailureState] = useState<{ identity: string; message: string } | null>(null)
  const [loadedState, setLoadedState] = useState<LoadedState | null>(null)
  const [previewState, setPreviewState] = useState<PreviewState | null>(null)
  // 渲染消费响应式所有权，异步清理仍用 ref 保证不碰后续批次。
  const [urlOwner, setUrlOwner] = useState<string[] | null>(null)
  const [verifiedIdentity, setVerifiedIdentity] = useState<string | null>(null)
  const [, setRetiredEpoch] = useState(0)
  const [imageFailure, setImageFailure] = useState<{ identity: string; message: string } | null>(null)
  const [pickedPartId, setPickedPartId] = useState<string | null>(null)
  const [zoom, setZoom] = useState<1 | 1.5 | 2>(1)
  const [lightboxOpen, setLightboxOpen] = useState(false)
  const [solutionEditorPart, setSolutionEditorPart] = useState<string | null>(null)

  useEffect(() => {
    if (!lightboxOpen) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setLightboxOpen(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [lightboxOpen])
  const readinessRef = useRef(onReadiness)
  const verificationRef = useRef(onMaterialVerification)
  const loadedRef = useRef<LoadedState | null>(null)
  const verifiedIdentityRef = useRef<string | null>(null)
  const urlsRef = useRef<string[]>([])
  const retiredUrlsRef = useRef<string[][]>([])
  const mountedRef = useRef(true)
  const figureSourceRef = useRef<CandidateFigureSource>({ figures, evidence })

  useEffect(() => {
    readinessRef.current = onReadiness
    verificationRef.current = onMaterialVerification
  }, [onMaterialVerification, onReadiness])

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
  const loadIdentity = `${materialKey}:${contentHash}:${candidateVersion ?? ''}`
  const failure = failureState?.identity === loadIdentity ? failureState.message : null
  const imageProblem = imageFailure?.identity === materialKey ? imageFailure.message : null
  const noteImageProblem = (message: string) => {
    setImageFailure((current) => current?.identity === materialKey ? current : { identity: materialKey, message })
  }

  useEffect(() => {
    const controller = new AbortController()
    const generation = sourceMaterialCacheGeneration()
    let active = true
    let pendingUrls: string[] | null = null
    const expected = { candidateId, bundleHash, contentHash }
    const currentProblems = problemKey ? problemKey.split('\0') : []
    const discard = (message: string) => {
      // 在途批次要等自己的 allSettled 收尾才移交 URL；已完成材料可直接退役。
      if (urlsRef.current !== pendingUrls) retiredUrlsRef.current.push(urlsRef.current)
      urlsRef.current = []
      setUrlOwner(null)
      loadedRef.current = null
      verifiedIdentityRef.current = null
      setLoadedState(null)
      setPreviewState(null)
      setVerifiedIdentity(null)
      setFailureState({ identity: loadIdentity, message })
    }
    // clear/pagehide（以及调用 clear 的授权失败入口）即时撤销预览和 ready，停止在途等待。
    // loader 仍会 allSettled 收尾，不能从 abort 旁路提前回收正在解码的本批 URL。
    const unsubscribe = subscribeSourceMaterialInvalidation((failure) => {
      if (!active) return
      // 自己的 comparison 失败必须保留准确原因；其他批次只能使本视图泛化失效。
      const reason = failure?.signal === controller.signal ? failure.message : '确认材料缓存已失效，请重新加载。'
      discard(reason)
      controller.abort()
      verificationRef.current?.(null)
      readinessRef.current?.({ ready: false, version: null, bundleHash, contentHash, reason })
    })
    const apply = (bundle: LoadedSourceMaterials) => {
      if (!active || controller.signal.aborted) return
      if (generation !== sourceMaterialCacheGeneration()) {
        discard('确认材料缓存已失效，请重新加载。')
        return
      }
      if (candidateVersion !== undefined && bundle.comparison.version !== candidateVersion) {
        discard('确认材料与当前题目版本不一致，不能据此通过。')
        return
      }
      const state: LoadedState = { materialKey, generation, expected, bundle, urls: urlsRef.current }
      loadedRef.current = state
      verifiedIdentityRef.current = loadIdentity
      setLoadedState(state)
      setPreviewState(null)
      setVerifiedIdentity(loadIdentity)
      setFailureState(null)
    }
    const fullLoad = async () => {
      // 同摘要保存或签名变化时也必须先撤销旧 ready；不能等新预览到达才撤销。
      verificationRef.current?.(null)
      readinessRef.current?.({ ready: false, version: null, bundleHash, contentHash, reason: null })
      // 先移交旧 URL，等 React 不再渲染其引用后统一释放；签名不变刷新不会走这里。
      retiredUrlsRef.current.push(urlsRef.current)
      // 旧材料不能在快速切回原题时误走「只换正文摘要」的 URL 复用。
      loadedRef.current = null
      verifiedIdentityRef.current = null
      setLoadedState(null)
      setPreviewState(null)
      setVerifiedIdentity(null)
      // 只有真正重载资源才重置 img 兜底；签名不变的正文保存绝不洗掉旧错误。
      setImageFailure(null)
      const urls: string[] = []
      pendingUrls = urls
      urlsRef.current = urls
      setUrlOwner(urls)
      try {
        // 补图资产只在候选当前 figures/figure_refs 里；确认包看不到它们，但要和确认包配图一起核对。
        const result = await loadSourceMaterials(
          expected, currentProblems, controller.signal, urls, figureSourceRef.current, attempt > 0,
          (preview) => {
            if (!active || controller.signal.aborted || generation !== sourceMaterialCacheGeneration()) return
            setPreviewState({ materialKey, generation, expected, preview, urls })
          },
        )
        if (!active || controller.signal.aborted) return
        if (result.kind === 'failed') {
          discard(result.message)
          return
        }
        apply(result.bundle)
      } finally {
        // 迟到收尾只碰本批 URL，不能释放后续新批次持有的材料。
        if (urlsRef.current !== urls || !active || controller.signal.aborted) {
          if (mountedRef.current) {
            retiredUrlsRef.current.push(urls)
            // 此时已全批收尾，安排一次提交后清理，不依赖后续用户交互触发渲染。
            setRetiredEpoch((value) => value + 1)
          } else releaseMaterialUrls(urls)
          if (urlsRef.current === urls) urlsRef.current = []
        }
        pendingUrls = null
      }
    }
    const refresh = async (previous: LoadedState) => {
      const result = await refreshSourceMaterials(expected, previous.bundle, controller.signal)
      if (!active || controller.signal.aborted) return
      if (result.kind === 'failed') {
        discard(result.message)
        return
      }
      if (result.kind === 'changed') {
        await fullLoad()
        return
      }
      apply(result.bundle)
    }
    const run = async () => {
      await Promise.resolve()
      if (!active || controller.signal.aborted) return
      verifiedIdentityRef.current = null
      verificationRef.current?.(null)
      readinessRef.current?.({ ready: false, version: null, bundleHash, contentHash, reason: null })
      const previous = loadedRef.current
      // 只换内容摘要时走轻量刷新：重取对照并重新核对，材料对象 URL 原样复用。
      const reusable = previous !== null
        && previous.generation === generation
        && previous.materialKey === materialKey
        && previous.expected.candidateId === candidateId
        && previous.expected.bundleHash === bundleHash
        && (previous.expected.contentHash !== contentHash || previous.bundle.comparison.version !== candidateVersion)
      if (reusable) await refresh(previous)
      else await fullLoad()
    }
    void run().catch((reason: unknown) => {
      if (!active || controller.signal.aborted) return
      discard(toErrorView(reason).message)
    })
    return () => {
      active = false
      unsubscribe()
      controller.abort()
      verifiedIdentityRef.current = null
      verificationRef.current?.(null)
      readinessRef.current?.({ ready: false, version: null, bundleHash, contentHash, reason: null })
      // 取消在途整包后停止所有新 URL 创建；已有预览等 DOM 移除后回收，完成材料可供轻量刷新复用。
      if (pendingUrls && urlsRef.current === pendingUrls) urlsRef.current = []
    }
  }, [attempt, bundleHash, candidateId, candidateVersion, contentHash, loadIdentity, materialKey, problemKey])

  // 只在新画面提交、旧 img/iframe 已不再引用时回收。预览和最终材料共用同一份所有权列表。
  useEffect(() => {
    const retired = retiredUrlsRef.current.splice(0)
    retired.forEach(releaseMaterialUrls)
  })

  // 整窗卸载时 DOM 已移除，回收当前与尚未来得及提交清理的退休批次。
  useEffect(() => {
    mountedRef.current = true
    // 容器本身不替换；只 splice 其内容，卸载清理持有与各批次相同的退休队列。
    const retiredUrls = retiredUrlsRef.current
    return () => {
      mountedRef.current = false
      releaseMaterialUrls(urlsRef.current)
      urlsRef.current = []
      retiredUrls.splice(0).forEach(releaseMaterialUrls)
    }
  }, [])

  // 就绪只在这里上报：失败、图片错误，或已按当前摘要核对的材料。
  useEffect(() => {
    const report = (readiness: SourceReadiness, verification: SourceMaterialVerification | null = null) => {
      verificationRef.current?.(verification)
      readinessRef.current?.(readiness)
    }
    if (failure) {
      report({ ready: false, version: null, bundleHash, contentHash, reason: failure })
      return
    }
    if (imageProblem) {
      report({ ready: false, version: null, bundleHash, contentHash, reason: imageProblem })
      return
    }
    if (!loadedState
      || verifiedIdentity !== loadIdentity
      || verifiedIdentityRef.current !== loadIdentity
      || loadedState.urls !== urlsRef.current
      || loadedState.materialKey !== materialKey
      || loadedState.expected.candidateId !== candidateId
      || loadedState.expected.bundleHash !== bundleHash
      || loadedState.expected.contentHash !== contentHash
      || (candidateVersion !== undefined && loadedState.bundle.comparison.version !== candidateVersion)) {
      report({ ready: false, version: null, bundleHash, contentHash, reason: null })
      return
    }
    if (loadedState.generation !== sourceMaterialCacheGeneration()) {
      report({ ready: false, version: null, bundleHash, contentHash, reason: '确认材料缓存已失效，请重新加载。' })
      return
    }
    const blocked = loadedState.bundle.issues[0] ?? null
    report({
      ready: blocked === null,
      version: loadedState.bundle.comparison.version,
      bundleHash: loadedState.bundle.comparison.bundle_hash,
      contentHash: loadedState.bundle.comparison.content_hash,
      reason: blocked,
    }, blocked === null ? {
      candidateId,
      bundleHash,
      contentHash,
      version: loadedState.bundle.comparison.version,
      generation: loadedState.generation,
      signature: JSON.stringify([materialSignature(loadedState.bundle.comparison), figureSignature, problemKey]),
    } : null)
  }, [bundleHash, candidateId, candidateVersion, contentHash, failure, figureSignature, imageProblem, loadIdentity, loadedState, materialKey, problemKey, verifiedIdentity])

  const currentGeneration = sourceMaterialCacheGeneration()
  const loaded = !failure && loadedState?.materialKey === materialKey
    && loadedState.generation === currentGeneration && loadedState.urls === urlOwner
    ? loadedState.bundle : null
  const preview = !failure && previewState?.materialKey === materialKey
    && previewState.generation === currentGeneration && previewState.urls === urlOwner
    && previewState.expected.contentHash === contentHash ? previewState.preview : null
  const display = loaded ?? preview
  const comparison = display?.comparison
  const pending = !loaded || loadedState?.expected.contentHash !== contentHash || verifiedIdentity !== loadIdentity
  const isZjwQuestion = comparison?.source_type === 'zjw_question'
  const isManualSource = comparison?.source_type === 'pdf_manual'
  const selected = loaded
    ? comparison?.parts.find((part) => part.part_id === pickedPartId) ?? comparison?.parts[0]
    : comparison?.parts[0]
  // 候选 DTO 不带裁剪任务 id，只能从确认材料的受控预览路径读回来；读不到就不给退回入口。
  const jobId = comparison ? sourceJobId(comparison) : null
  const activePartUrl = selected && display ? display.partUrls[selected.part_id] : undefined
  const solutionPart = isZjwQuestion && (selected?.role === 'answer_solution' || selected?.role === 'solution') ? selected : null
  const solutionImageSha = solutionPart?.image_sha256
  const solutionFigureNotice = isZjwQuestion && onSaveSolutionFigures ? solutionFigureReviewMessage(evidence) : null

  useEffect(() => {
    return () => {
      if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current)
    }
  }, [])

  useEffect(() => {
    if (!locateRef) return
    const focusPanel = () => {
      const element = sectionRef.current
      if (element) {
        if (typeof element.scrollIntoView === 'function') {
          element.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
        }
        element.focus({ preventScroll: true })
      }
      setHighlighted(true)
      if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current)
      highlightTimerRef.current = setTimeout(() => setHighlighted(false), 1500)
    }

    locateRef.current = (partIds: string[]) => {
      focusPanel()
      if (failure) {
        return { ok: false, message: '原图确认材料加载失败，请在右侧原图区重试加载。' }
      }
      if (!comparison || !display) {
        return { ok: false, message: '原图确认材料尚未加载完成，请稍后在右侧原图区查看。' }
      }
      if (partIds.length > 0) {
        const matched = comparison.parts.find((part) => partIds.includes(part.part_id))
        if (!matched) {
          return { ok: false, message: '原图区未找到对应片段，请直接核对当前原图或检查材料是否缺失。' }
        }
        setPickedPartId(matched.part_id)
        const partUrl = display.partUrls[matched.part_id]
        const partName = `${roleLabel(matched.role)}${!isZjwQuestion && matched.page_no ? ` · 第 ${matched.page_no} 页` : ''}`
        if (!partUrl) {
          return { ok: false, message: `已切到原图片段（${partName}），但该片段图像未加载成功。` }
        }
        return { ok: true, message: `已定位到原图区：${partName}` }
      }
      if (!activePartUrl) {
        return { ok: false, message: '已定位到原图区，但当前片段图像未加载成功。' }
      }
      return { ok: true, message: '已定位到原图对照区。' }
    }
    return () => {
      locateRef.current = null
    }
  }, [activePartUrl, comparison, display, failure, isZjwQuestion, locateRef])

  return (
    <section
      ref={sectionRef}
      tabIndex={-1}
      aria-label="确认材料对照"
      className={`flex min-h-[42rem] min-w-0 flex-col rounded-xl border bg-white p-4 outline-none transition-shadow xl:sticky xl:top-6 xl:max-h-[calc(100vh-3rem)] xl:overflow-y-auto ${highlighted ? 'border-indigo-400 ring-2 ring-indigo-500/40' : 'border-slate-200'}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold text-slate-950">原题对照</h2>
        <div className="flex items-center gap-2">
          <MineruReuseStatus evidence={evidence} onReparse={onReparse} disabled={pending || reparseDisabled} regenerationStatus={regenerationStatus} />
          {onReopenCrop && jobId && !isZjwQuestion ? (
            <button type="button" disabled={pending || reopenDisabled} onClick={() => onReopenCrop(jobId)} className="whitespace-nowrap rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50">退回裁剪修改</button>
          ) : null}
        </div>
      </div>
      {isManualSource ? <p className="mt-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-950">人工确认的 PDF 裁片来源（不是 MinerU 识别结果）。确认仅证明裁片范围，文字与题型仍需补录、核对；来源加载失败时不能通过审核。</p> : null}
      {regenerationError ? (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">重解析失败：{regenerationError}</p>
      ) : null}
      {failure ? (
        <div role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">
          <p>{failure}</p>
          <p className="mt-1">确认材料没有加载完成，不能据此通过。</p>
          <button type="button" onClick={() => setAttempt((value) => value + 1)} className="mt-3 rounded-lg border border-red-300 bg-white px-3 py-1.5 text-xs font-medium">重试加载确认材料</button>
        </div>
      ) : null}
      {!comparison || !display || !selected ? (
        failure ? null : <p role="status" className="mt-4 text-sm text-slate-600">正在加载确认材料…</p>
      ) : (
        <div className="mt-4 space-y-4">
          {pending ? <p role="status" className="text-sm text-slate-600">正在加载确认材料…当前仅供只读预览，尚不能通过。</p> : null}
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
            <div className="flex flex-wrap gap-2">
              <span>答案：{isZjwQuestion && comparison.answer_state === 'not_selected' ? '本次未采集' : sourceStateLabel(comparison.answer_state)}</span>
              <span>解析：{isZjwQuestion && comparison.solution_state === 'not_selected' ? '本次未采集' : sourceStateLabel(comparison.solution_state)}</span>
            </div>
            {activePartUrl ? (
              <div className="flex items-center gap-1.5">
                {([1, 1.5, 2] as const).map((level) => (
                  <button
                    key={level}
                    type="button"
                    aria-pressed={zoom === level}
                    onClick={() => setZoom(level)}
                    className={`rounded border px-2 py-0.5 text-xs ${zoom === level ? 'border-indigo-500 bg-indigo-50 font-medium text-indigo-700' : 'border-slate-200 text-slate-600 hover:bg-slate-50'}`}
                  >
                    {Math.round(level * 100)}%
                  </button>
                ))}
                <button
                  type="button"
                  onClick={() => setLightboxOpen(true)}
                  className="rounded border border-slate-200 px-2 py-0.5 text-xs text-slate-700 hover:bg-slate-50"
                >
                  放大查看
                </button>
              </div>
            ) : null}
          </div>
          {loaded?.issues.map((issue) => <p key={issue} role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{issue}</p>)}
          {solutionFigureNotice ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{solutionFigureNotice}</p> : null}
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
                disabled={pending}
                onClick={() => setPickedPartId(part.part_id)}
                className={`rounded-lg border px-3 py-2 text-left text-xs ${part.part_id === selected.part_id ? 'border-blue-500 bg-blue-50 text-blue-800' : 'border-slate-200 text-slate-600'}`}
              >
                {roleLabel(part.role)}{!isZjwQuestion ? ` · 第 ${part.page_no ?? '未知'} 页` : ''}{comparison.parts.filter((item) => item.role === part.role).length > 1 ? ` · ${index + 1}` : ''}
              </button>
            ))}
          </div> : null}
          {solutionPart && solutionImageSha && activePartUrl && onSaveSolutionFigures && onRefreshSolutionFigures ? (
            <>
              <button type="button" disabled={pending || Boolean(imageProblem) || solutionFiguresDisabled} onClick={() => setSolutionEditorPart(solutionPart.part_id)} className="rounded-lg border border-blue-200 px-3 py-2 text-sm font-medium text-blue-800 hover:bg-blue-50 disabled:opacity-50">框选解析配图</button>
              {solutionEditorPart === solutionPart.part_id ? (
                <SolutionFigureEditor
                  imageUrl={activePartUrl}
                  initialRevision={{
                    version: comparison.version,
                    savedRects: savedSolutionFigureRects(evidence, solutionPart.part_id),
                    save: (rects, reason, confirmFewer) => onSaveSolutionFigures(solutionPart.part_id, solutionImageSha, rects, reason, confirmFewer),
                  }}
                  disabled={pending || Boolean(imageProblem) || solutionFiguresDisabled}
                  onRefresh={(version) => onRefreshSolutionFigures(solutionPart.part_id, solutionImageSha, version)}
                  onClose={() => setSolutionEditorPart(null)}
                  onImageError={() => {
                    setSolutionEditorPart(null)
                    noteImageProblem(PART_IMAGE_PROBLEM)
                  }}
                />
              ) : null}
            </>
          ) : null}
          <figure className="w-full overflow-x-auto bg-white">
            {activePartUrl ? (
              // eslint-disable-next-line @next/next/no-img-element -- blob from the authenticated API cannot use the image optimizer.
              <img
                src={activePartUrl}
                alt={`原题 · ${roleLabel(selected.role)}`}
                style={zoom > 1 ? { width: `${zoom * 100}%`, maxWidth: 'none' } : undefined}
                className="block h-auto w-full cursor-zoom-in object-contain"
                onClick={() => setLightboxOpen(true)}
                onError={() => noteImageProblem(PART_IMAGE_PROBLEM)}
              />
            ) : <p className="text-sm text-red-700">这一片段的图像没有加载，不能用示意图代替。</p>}
          </figure>
          {onSupplement && !isZjwQuestion ? (
            <PartSupplement
              key={selected.part_id}
              part={selected}
              imageUrl={activePartUrl}
              disabled={pending || supplementDisabled}
              note={supplementNote}
              onSubmit={onSupplement}
            />
          ) : null}
          {!isZjwQuestion && comparison.crop_pdf_path ? (
            <SourcePdfPreview key={`${candidateId}:${bundleHash}:${comparison.crop_pdf_sha256}`} pdfUrl={loaded?.pdfUrl ?? null} />
          ) : null}
        </div>
      )}
      {lightboxOpen && activePartUrl && selected ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="原题大图预览"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4"
          onMouseDown={(event) => { if (event.target === event.currentTarget) setLightboxOpen(false) }}
        >
          <div className="relative max-h-[92vh] max-w-[92vw] overflow-auto rounded-xl bg-white p-3 shadow-2xl">
            <div className="mb-2 flex items-center justify-between gap-4">
              <span className="text-sm font-medium text-slate-800">原题 · {roleLabel(selected.role)}</span>
              <button
                type="button"
                onClick={() => setLightboxOpen(false)}
                className="rounded-lg border border-slate-300 px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                关闭
              </button>
            </div>
            {/* eslint-disable-next-line @next/next/no-img-element -- authenticated blob URL */}
            <img src={activePartUrl} alt={`原题大图 · ${roleLabel(selected.role)}`} className="block max-h-[82vh] w-auto max-w-none object-contain" />
          </div>
        </div>
      ) : null}
    </section>
  )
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
