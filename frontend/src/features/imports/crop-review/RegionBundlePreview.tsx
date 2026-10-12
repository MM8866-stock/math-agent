// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/RegionBundlePreview.tsx）。
/**
 * 模块职责：保存版本的材料包预览（逐题图片与 PDF），只展示服务端已生成的内容。
 */

'use client'

import { useCallback, useEffect, useState } from 'react'
import { getImportBundleImage, getImportBundlePdf, type RegionQuestionV2Dto } from '@/lib/api'
import { useRegionAsset, type RegionAssetStatus } from './useRegionAsset'

interface BundleProps {
  jobId: string
  revision: number
  question: RegionQuestionV2Dto | undefined
  hash: string | null | undefined
  pdfRequested: boolean
  onRequestPdf: () => void
  onStatus: (key: string, status: RegionAssetStatus) => void
}

/** 展示服务端保存版本，不把本地矩形或旧预览 URL 冒充材料包。 */
export function RegionBundlePreview({ jobId, revision, question, hash, pdfRequested, onRequestPdf, onStatus }: BundleProps) {
  return <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4" aria-label="保存版本材料预览">
    <h2 className="font-semibold">保存版本材料预览 · v{revision}</h2>
    <p className="text-xs text-slate-500">此处仅显示服务端生成的逐题材料；本地编辑须保存后才会更新。图形和表格按片段角色展示。</p>
    {!question || !hash ? <p className="text-sm text-amber-800">当前题目尚无已生成材料，请先保存。</p> : <>
      <p className="break-all font-mono text-[11px] text-slate-500">bundle_hash: {hash}</p>
      {question.parts.map((part, index) => <div key={part.part_id} className="space-y-2 rounded border p-2">
        <h3 className="text-xs font-medium">片段 {index + 1} · {part.role} · 第 {part.page_no} 页</h3>
        <BundleImage jobId={jobId} revision={revision} questionKey={question.question_key} partId={part.part_id} hash={hash} onStatus={onStatus} />
      </div>)}
      {!pdfRequested ? <button type="button" onClick={onRequestPdf} className="rounded border px-3 py-2 text-sm">加载本题 PDF</button>
        : <BundlePdf jobId={jobId} revision={revision} questionKey={question.question_key} hash={hash} onStatus={onStatus} />}
    </>}
  </section>
}

interface AssetProps {
  jobId: string
  revision: number
  questionKey: string
  hash: string
  onStatus: (key: string, status: RegionAssetStatus) => void
}

function BundleImage({ jobId, revision, questionKey, partId, hash, onStatus }: AssetProps & { partId: string }) {
  const key = `image:${questionKey}:${partId}`
  const load = useCallback((signal: AbortSignal) => getImportBundleImage(jobId, questionKey, partId, hash, revision, signal), [jobId, questionKey, partId, hash, revision])
  const asset = useRegionAsset(`${jobId}:${revision}:${hash}:${key}`, load)
  const [decoded, setDecoded] = useState('')
  const status: RegionAssetStatus = asset.error ? 'error' : asset.url && asset.url === decoded ? 'ready' : 'loading'
  useEffect(() => { onStatus(key, status) }, [onStatus, key, status])
  if (asset.error) return <div role="alert" className="space-y-2 text-xs text-red-700">
    <p>材料片段 {partId} 加载失败：{asset.error}</p>
    <button type="button" onClick={asset.retry} className="rounded border px-2 py-1">重试材料片段 {partId}</button>
  </div>
  if (!asset.url) return <p role="status" className="text-xs text-slate-500">正在加载材料片段 {partId}…</p>
  // eslint-disable-next-line @next/next/no-img-element -- 受控材料图像是鉴权接口返回的 blob URL，无法交给图片优化器。
  return <img src={asset.url} alt={`材料 ${questionKey} 片段 ${partId}`} className="h-auto w-full" onLoad={(event) => {
    if (event.currentTarget.naturalWidth > 0 && event.currentTarget.naturalHeight > 0) setDecoded(asset.url)
    else asset.fail('材料图像无法显示，请重试。')
  }} onError={() => asset.fail('材料图像无法显示，请重试。')} />
}

function BundlePdf({ jobId, revision, questionKey, hash, onStatus }: AssetProps) {
  const key = `pdf:${questionKey}`
  const load = useCallback((signal: AbortSignal) => getImportBundlePdf(jobId, questionKey, hash, revision, signal), [jobId, questionKey, hash, revision])
  const asset = useRegionAsset(`${jobId}:${revision}:${hash}:${key}`, load)
  const status: RegionAssetStatus = asset.error ? 'error' : asset.url ? 'ready' : 'loading'
  useEffect(() => { onStatus(key, status) }, [onStatus, key, status])
  if (asset.error) return <div role="alert" className="space-y-2 text-xs text-red-700">
    <p>材料 PDF 加载失败：{asset.error}</p><button type="button" onClick={asset.retry} className="rounded border px-2 py-1">重试材料 PDF</button>
  </div>
  if (!asset.url) return <p role="status" className="text-xs text-slate-500">正在加载材料 PDF…</p>
  return <a href={asset.url} target="_blank" rel="noopener noreferrer" className="inline-block rounded border px-3 py-2 text-sm text-blue-700">查看本题材料 PDF（新窗口）</a>
}
