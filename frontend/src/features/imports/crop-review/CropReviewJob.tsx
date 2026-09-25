'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import {
  confirmImportRegions,
  getImportPagePreview,
  getImportRegions,
  saveImportRegions,
  type RegionDetailDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { CropReviewWorkspace, type CropNotice } from './CropReviewWorkspace'
import { draftFromRegions, regionsFromDraft, warningsToAccept } from './regionDraft'
import type { CropDraft } from './mockData'

/** 原页缩略图按需加载，避免一次任务取回几十页图片。 */
const MAX_PREVIEW_PAGES = 12

type JsonQuestion = Record<string, unknown>

// 区域来源必须显式写出来：模型不可用时系统会退回本地规则，用户不该被蒙在鼓里。
const routeLabels: Record<string, string> = {
  vision_labels: '图文标注定位',
  text_labels: '文本标注定位',
  vision_llm: '视觉模型定位',
  text_anchor_rules: '题号锚点定位',
  text_llm_blocks: '文本模型分组',
  injected_locator: '测试注入定位',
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

export function CropReviewJob({ jobId }: { jobId: string }) {
  const [detail, setDetail] = useState<RegionDetailDto | null>(null)
  const [draft, setDraft] = useState<CropDraft | null>(null)
  const [savedSnapshot, setSavedSnapshot] = useState('')
  const [pageImages, setPageImages] = useState<Record<number, string>>({})
  const [notice, setNotice] = useState<CropNotice | null>(null)
  const [busy, setBusy] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const objectUrls = useRef<string[]>([])

  const applyDetail = useCallback((next: RegionDetailDto) => {
    const mode = next.recognition_mode === 'vision_llm' ? 'vision' : 'mineru'
    const built = draftFromRegions(next.questions as unknown as JsonQuestion[], mode)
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
    getImportRegions(jobId)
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
    }
  }, [jobId, applyDetail])

  useEffect(() => () => {
    objectUrls.current.forEach((url) => URL.revokeObjectURL(url))
    objectUrls.current = []
  }, [])

  const pageCount = useMemo(() => {
    if (!detail) return 1
    const pages = detail.questions.flatMap((question) => question.parts.map((part) => part.page_no))
    return Math.max(1, ...pages)
  }, [detail])

  const previewPages = Math.min(pageCount, MAX_PREVIEW_PAGES)

  useEffect(() => {
    if (!detail) return
    let cancelled = false
    const hydrate = async () => {
      for (let page = 1; page <= previewPages; page += 1) {
        if (cancelled) return
        try {
          const blob = await getImportPagePreview(jobId, page)
          const url = URL.createObjectURL(blob)
          if (cancelled) {
            URL.revokeObjectURL(url)
            return
          }
          objectUrls.current.push(url)
          setPageImages((previous) => ({ ...previous, [page]: url }))
        } catch {
          // 单页预览失败不阻塞校对，缺图时界面回落到内置示意图。
        }
      }
    }
    void hydrate()
    return () => {
      cancelled = true
    }
  }, [detail, jobId, previewPages])

  const dirty = draft !== null && JSON.stringify(draft) !== savedSnapshot
  const confirmed = detail !== null && detail.confirmed_revision === detail.revision
  const locked = detail === null || detail.status !== 'awaiting_region_review'

  const changeDraft = useCallback((next: CropDraft) => {
    setDraft(next)
    setNotice(null)
  }, [])

  async function save() {
    if (!detail || !draft) return
    setBusy(true)
    setNotice(null)
    try {
      const manifest = {
        schema_version: 'question-regions-v1',
        questions: regionsFromDraft(draft, detail.questions as unknown as JsonQuestion[]),
      }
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
    if (!detail || !draft) return
    setBusy(true)
    setNotice(null)
    try {
      const accepted = warningsToAccept(draft, detail.questions as unknown as JsonQuestion[])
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

  if (loadError && !detail) {
    return (
      <main className="mx-auto max-w-3xl p-6">
        <p className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">{loadError}</p>
      </main>
    )
  }
  if (!detail || !draft) {
    return <main className="mx-auto max-w-3xl p-6 text-sm text-slate-600">正在读取裁剪清单…</main>
  }

  const modeLabel = detail.recognition_mode === 'mineru_llm' ? 'MinerU + LLM' : '视觉 LLM'
  const reason = shortReason(detail.route_reason)
  const note = detail.route_note ? ` · ${detail.route_note}` : ''
  return (
    <CropReviewWorkspace
      draft={draft}
      pageCount={pageCount}
      pageImages={previewPages > 0 ? pageImages : undefined}
      title="裁剪校对"
      subtitle={`${detail.questions.length} 道题 · 裁剪修订 v${detail.revision} · ${modeLabel}${previewPages < pageCount ? ` · 仅预览前 ${previewPages} 页` : ''}${reason ? ` · ${reason}` : ''}${note}`}
      badge={`区域来源：${routeLabel(detail.route)}`}
      footerNote="保存后由服务端按新坐标重新生成逐题 PDF 和图片；确认前不会调用逐题识别。"
      notice={notice}
      dirty={dirty}
      confirmed={confirmed}
      busy={busy}
      locked={locked}
      modeLocked
      onDraftChange={changeDraft}
      onSave={() => void save()}
      onConfirm={() => void confirm()}
      onReset={() => void load()}
      resetLabel="恢复模型建议"
      extraFooter={locked && !confirmed ? <p className="mt-1 text-amber-700">任务当前状态为 {detail.status}，不能修改裁剪。</p> : null}
    />
  )
}
