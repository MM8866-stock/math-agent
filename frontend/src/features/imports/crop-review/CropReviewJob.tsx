// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/CropReviewJob.tsx）。
/**
 * 模块职责：真实导入任务的裁剪审核容器，负责加载区域详情、原页预览与保存/确认。
 */

'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'

import {
  confirmImportRegions,
  getImportPagePreview,
  getImportRegions,
  isRegionDetailV2,
  saveImportRegions,
  type RegionDetailDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toStatusView } from '@/lib/view-models/status'
import { CropReviewWorkspace, type CropNotice } from './CropReviewWorkspace'
import { draftFromRegions, manifestFromDraft, manualRegionIds, warningsToAccept } from './regionDraft'
import type { CropDraft } from './mockData'
import { MineruRegionReview } from './MineruRegionReview'

// 区域来源必须显式写出来：模型不可用时系统会退回本地规则，用户不该被蒙在鼓里。
const routeLabels: Record<string, string> = {
  vision_labels: '图文标注定位',
  text_labels: '文本标注定位',
  vision_llm: '视觉模型定位',
  text_anchor_rules: '题号锚点定位',
  text_llm_blocks: '文本模型分组',
  injected_locator: '测试注入定位',
}

// 原页预览按任务分桶缓存：换任务或释放时统一中止请求并回收 objectURL。
interface PreviewBucket {
  urls: Map<number, string>
  inflight: Map<number, AbortController>
  failed: Set<number>
  generation: number
}
function routeLabel(route: string | null): string {
  if (!route) return '未知'
  return routeLabels[route] || route
}

function shortReason(reason: string | null): string {
  if (!reason) return ''
  const cleaned = reason.replace(/\s+/g, ' ').trim()
  return cleaned.length > 48 ? `${cleaned.slice(0, 48)}…` : cleaned
}

function pageCountFromDetail(detail: RegionDetailDto): number {
  const declared = detail.page_count
  if (typeof declared === 'number' && Number.isInteger(declared) && declared >= 1) return declared
  let maxPage = 1
  detail.questions.forEach((question) => {
    question.parts.forEach((part) => {
      if (typeof part.page_no === 'number' && Number.isInteger(part.page_no) && part.page_no >= 1) {
        maxPage = Math.max(maxPage, part.page_no)
      }
    })
  })
  return maxPage
}

function isAbortError(reason: unknown): boolean {
  if (typeof reason !== 'object' || reason === null) return false
  const name = 'name' in reason ? reason.name : undefined
  const code = 'code' in reason ? reason.code : undefined
  return name === 'AbortError' || name === 'CanceledError' || code === 'ERR_CANCELED'
}

function releaseBucket(bucket: PreviewBucket) {
  bucket.generation += 1
  bucket.inflight.forEach((controller) => controller.abort())
  bucket.inflight.clear()
  bucket.failed.clear()
  bucket.urls.forEach((url) => URL.revokeObjectURL(url))
  bucket.urls.clear()
}

/** 渲染任务级裁剪审核：加载区域清单与原页，按流水线版本切换旧工作区或新版校对界面。 */
export function CropReviewJob({ jobId }: { jobId: string }) {
  const [detail, setDetail] = useState<RegionDetailDto | null>(null)
  const [draft, setDraft] = useState<CropDraft | null>(null)
  const [savedSnapshot, setSavedSnapshot] = useState('')
  const [pageImages, setPageImages] = useState<Record<number, string>>({})
  const [previewErrors, setPreviewErrors] = useState<Record<number, string>>({})
  const [previewJobId, setPreviewJobId] = useState(jobId)
  const [notice, setNotice] = useState<CropNotice | null>(null)
  const [busy, setBusy] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const bucket = useRef<PreviewBucket>({
    urls: new Map(),
    inflight: new Map(),
    failed: new Set(),
    generation: 0,
  })
  const ownerJobId = useRef(jobId)

  const applyDetail = useCallback((next: RegionDetailDto) => {
    const mode = next.recognition_mode === 'vision_llm' ? 'vision' : 'mineru'
    const built = draftFromRegions(next.questions, mode)
    setDetail(next)
    setDraft(built)
    setSavedSnapshot(JSON.stringify(built))
  }, [])

  const load = useCallback(async () => {
    try {
      applyDetail(await getImportRegions(jobId))
      setLoadError(null)
    } catch (reason) {
      setLoadError(toErrorView(reason).message)
    }
  }, [jobId, applyDetail])

  useEffect(() => {
    let cancelled = false
    const controller = new AbortController()
    getImportRegions(jobId, controller.signal)
      .then((next) => {
        if (cancelled) return
        applyDetail(next)
        setLoadError(null)
      })
      .catch((reason) => {
        if (!cancelled) setLoadError(toErrorView(reason).message)
      })
    return () => {
      cancelled = true
      controller.abort()
    }
  }, [jobId, applyDetail])

  useEffect(() => {
    const current = bucket.current
    return () => {
      releaseBucket(current)
    }
  }, [jobId])

  const detailMatches = detail?.job_id === jobId
  const pageCount = detail && detailMatches ? pageCountFromDetail(detail) : 1
  const showingPreviews = previewJobId === jobId

  const requestPage = useCallback((page: number, force = false) => {
    if (!Number.isInteger(page) || page < 1 || page > pageCount) return
    const current = bucket.current
    if (ownerJobId.current !== jobId) {
      releaseBucket(current)
      ownerJobId.current = jobId
      setPreviewJobId(jobId)
      setPageImages({})
      setPreviewErrors({})
    }
    if (!force && (current.urls.has(page) || current.inflight.has(page) || current.failed.has(page))) return
    current.inflight.get(page)?.abort()
    if (force && current.urls.has(page)) {
      const previousUrl = current.urls.get(page)
      if (previousUrl) URL.revokeObjectURL(previousUrl)
      current.urls.delete(page)
      setPageImages((previous) => {
        if (!(page in previous)) return previous
        const next = { ...previous }
        delete next[page]
        return next
      })
    }
    setPreviewErrors((previous) => {
      if (!(page in previous)) return previous
      const next = { ...previous }
      delete next[page]
      return next
    })
    const controller = new AbortController()
    current.inflight.set(page, controller)
    const generation = current.generation
    const requestedJob = jobId
    void getImportPagePreview(jobId, page, controller.signal)
      .then((blob) => {
        if (current.generation !== generation || ownerJobId.current !== requestedJob || current.inflight.get(page) !== controller) {
          return
        }
        const url = URL.createObjectURL(blob)
        if (current.generation !== generation || ownerJobId.current !== requestedJob) {
          URL.revokeObjectURL(url)
          return
        }
        const previousUrl = current.urls.get(page)
        if (previousUrl) URL.revokeObjectURL(previousUrl)
        current.urls.set(page, url)
        current.failed.delete(page)
        setPageImages((previous) => ({ ...previous, [page]: url }))
      })
      .catch((reason: unknown) => {
        if (isAbortError(reason)) return
        if (current.generation !== generation || ownerJobId.current !== requestedJob) return
        current.failed.add(page)
        setPreviewErrors((previous) => ({ ...previous, [page]: toErrorView(reason).message }))
      })
      .finally(() => {
        if (current.inflight.get(page) === controller) current.inflight.delete(page)
      })
  }, [jobId, pageCount])

  const handlePageChange = useCallback((page: number) => {
    requestPage(page)
  }, [requestPage])

  const handleRequestPage = useCallback((page: number) => {
    const failed = ownerJobId.current === jobId && bucket.current.failed.has(page)
    requestPage(page, failed)
  }, [jobId, requestPage])

  const dirty = draft !== null && JSON.stringify(draft) !== savedSnapshot
  const confirmed = detailMatches && detail !== null && detail.confirmed_revision === detail.revision
  const locked = !detailMatches || detail === null || detail.status !== 'awaiting_region_review' || confirmed

  const changeDraft = useCallback((next: CropDraft) => {
    setDraft(next)
    setNotice(null)
  }, [])

  async function save() {
    if (!detail || !draft || !detailMatches || busy || locked) return
    setBusy(true)
    setNotice(null)
    try {
      const manifest = manifestFromDraft(draft, detail)
      const next = await saveImportRegions(jobId, detail.revision, manifest)
      applyDetail(next)
      setNotice({ kind: 'success', text: `裁剪修订 v${next.revision} 已保存，逐题裁图已重新生成。` })
    } catch (reason) {
      setNotice({ kind: 'error', text: toErrorView(reason).message })
    } finally {
      setBusy(false)
    }
  }

  async function confirm() {
    if (!detail || !draft || !detailMatches || busy || locked || dirty) return
    if (detail.errors.length || detail.questions.some((question) => !question.valid)) {
      setNotice({ kind: 'error', text: '仍有无效裁剪区域，请修正并保存后再确认。' })
      return
    }
    const failedPages = showingPreviews
      ? Object.entries(previewErrors)
        .filter(([, message]) => message.trim().length > 0)
        .map(([page]) => Number(page))
        .filter((page) => Number.isInteger(page))
        .sort((left, right) => left - right)
      : []
    if (failedPages.length > 0) {
      setNotice({
        kind: 'error',
        text: `第 ${failedPages.join('、')} 页原页预览加载失败，不能据此确认裁剪。请重试加载后再确认。`,
      })
      return
    }
    setBusy(true)
    setNotice(null)
    try {
      const accepted = warningsToAccept(draft, detail.questions)
      const result = await confirmImportRegions(jobId, detail.revision, accepted)
      setNotice({
        kind: 'success',
        text: result.dispatched ? '已确认裁剪，开始逐题识别。' : '该修订已经确认过，无需重复提交。',
      })
      await load()
    } catch (reason) {
      setNotice({ kind: 'error', text: toErrorView(reason).message })
    } finally {
      setBusy(false)
    }
  }

  if (loadError && !detailMatches) {
    return (
      <main className="mx-auto max-w-3xl space-y-4 p-6">
        <p role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">{loadError}</p>
        <div className="flex flex-wrap gap-2">
          <button type="button" onClick={() => void load()} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">
            重试加载
          </button>
          <Link href="/imports" className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800">
            返回导入中心
          </Link>
        </div>
      </main>
    )
  }
  if (!detail || !draft || !detailMatches) {
    return <main role="status" className="mx-auto max-w-3xl p-6 text-sm text-slate-600">正在读取裁剪清单…</main>
  }
  if (isRegionDetailV2(detail)) return <MineruRegionReview key={jobId} initialDetail={detail} />

  const modeLabel = detail.recognition_mode === 'mineru_llm' ? 'MinerU + LLM' : '视觉 LLM'
  const reason = shortReason(detail.route_reason)
  const note = detail.route_note ? ` · ${detail.route_note}` : ''
  return (
    <CropReviewWorkspace
      key={jobId}
      draft={draft}
      reservedRegionIds={manualRegionIds(draft, detail)}
      pageCount={pageCount}
      pageImages={showingPreviews ? pageImages : {}}
      previewErrors={showingPreviews ? previewErrors : {}}
      previewMode="source"
      title="裁剪校对"
      subtitle={`${detail.questions.length} 道题 · 裁剪修订 v${detail.revision} · ${modeLabel}${reason ? ` · ${reason}` : ''}${note}`}
      badge={`区域来源：${routeLabel(detail.route)}`}
      footerNote="保存后由服务端按新坐标重新生成逐题 PDF 和图片；确认前不会调用逐题识别。"
      notice={notice}
      dirty={dirty}
      confirmed={confirmed}
      busy={busy}
      locked={locked || busy}
      modeLocked
      onDraftChange={changeDraft}
      onPageChange={handlePageChange}
      onRequestPage={handleRequestPage}
      onSave={() => void save()}
      onConfirm={() => void confirm()}
      onReset={() => void load()}
      resetLabel="恢复模型建议"
      extraFooter={locked && !confirmed ? <p className="mt-1 text-amber-700">任务当前状态为「{toStatusView(detail.status).label}」，不能修改裁剪。</p> : null}
    />
  )
}
