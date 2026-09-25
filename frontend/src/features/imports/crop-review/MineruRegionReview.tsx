'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  confirmImportRegions, getImportRegions, isRegionDetailV2, reopenImportRegions, saveImportRegions,
  type RegionDetailDto, type RegionDetailV2Dto, type RegionDiagnosticDto, type RegionManifestV2Dto,
} from '@/lib/api'
import type { CropNotice } from './CropReviewWorkspace'
import { RegionBundlePreview } from './RegionBundlePreview'
import { RegionEvidencePanel } from './RegionEvidencePanel'
import { RegionManifestEditor } from './RegionManifestEditor'
import { manifestForSave } from './regionDraft'
import { v2DraftFromDetail, v2LocalIssues } from './regionV2Draft'
import { regionReviewError, type RegionAssetStatus } from './useRegionAsset'

type Operation = 'save' | 'confirm' | 'reopen' | 'refresh' | null

export function MineruRegionReview({ initialDetail }: { initialDetail: RegionDetailV2Dto }) {
  const [detail, setDetail] = useState(initialDetail)
  const [draft, setDraft] = useState(() => v2DraftFromDetail(initialDetail))
  const [savedSnapshot, setSavedSnapshot] = useState(() => snapshot(v2DraftFromDetail(initialDetail)))
  const [page, setPage] = useState(initialDetail.coverage_pages[0] ?? 1)
  const [selectedKey, setSelectedKey] = useState(initialDetail.questions[0]?.question_key ?? '')
  const [reviewedPages, setReviewedPages] = useState<number[]>([])
  const [focusBlockId, setFocusBlockId] = useState('')
  const [acceptedWarnings, setAcceptedWarnings] = useState<Record<string, boolean>>({})
  const [warningReasons, setWarningReasons] = useState<Record<string, string>>({})
  const [assets, setAssets] = useState<Record<string, RegionAssetStatus>>({})
  const [requestedPdfs, setRequestedPdfs] = useState<string[]>([])
  const [assetGeneration, setAssetGeneration] = useState(0)
  const [notice, setNotice] = useState<CropNotice | null>(null)
  const [operation, setOperation] = useState<Operation>(null)
  const [dialog, setDialog] = useState<'reopen' | 'refresh' | null>(null)
  const request = useRef(0)
  const editVersion = useRef(0)
  const activeRevision = useRef(detail.revision)
  const busy = useRef<Operation>(null)
  const active = useRef(true)
  useEffect(() => {
    active.current = true
    return () => { active.current = false; request.current += 1 }
  }, [])

  const locked = detail.confirmed_revision === detail.revision || detail.bundle_confirmation.active || detail.status !== 'awaiting_region_review'
  const readOnly = locked || (operation !== null && operation !== 'save')
  const dirty = snapshot(draft) !== savedSnapshot
  const localIssues = v2LocalIssues(draft)
  const currentQuestion = draft.questions.find((q) => q.question_key === selectedKey) ?? draft.questions[0]
  const questionKey = currentQuestion?.question_key ?? ''
  const savedQuestion = detail.questions.find((q) => q.question_key === questionKey)
  const warnings = [...new Set([...detail.warning_tokens, ...detail.low_confidence])]
  const missingHashes = detail.questions.some((q) => !hasHash(detail.draft_bundle_hashes[q.question_key]))
  const serverErrors = [...detail.errors, ...detail.questions.flatMap((q) => q.errors.map((code) => ({ question_key: q.question_key, code })))]
  const hard = detail.hard_errors.length > 0 || detail.diagnostics.some((issue) => issue.severity === 'error') || serverErrors.length > 0 || detail.questions.some((q) => !q.valid)
  const coverage = detail.coverage_pages
  const pagesReady = coverage.length > 0 && coverage.every((value) => Number.isInteger(value) && value >= 1 && value <= detail.page_count && reviewedPages.includes(value) && assets[`page:${value}`] === 'ready')
  const materialsReady = detail.questions.length > 0 && detail.questions.every((q) => q.parts.length > 0 && q.parts.every((part) => part.part_id && assets[`image:${q.question_key}:${part.part_id}`] === 'ready'))
  const reasonsReady = warnings.every((token) => acceptedWarnings[token] === true && Boolean(warningReasons[token]?.trim()) && (warningReasons[token]?.trim().length ?? 0) <= 200)
  const failedAssets = Object.entries(assets).filter(([, state]) => state === 'error').map(([key]) => key)
  const pdfsReady = requestedPdfs.every((key) => assets[`pdf:${key}`] === 'ready')
  const blockers = [
    ...(dirty ? ['存在未保存编辑，请先保存修订。'] : []),
    ...(missingHashes ? ['材料摘要为空，请先保存修订，由服务器生成材料后再核对。'] : []),
    ...(!hasHash(detail.evidence_hash) ? ['缺少有效证据摘要，请显式刷新详情；不能猜测 hash。'] : []),
    ...(hard ? ['仍有服务端硬错误或无效区域；reviewed 标记不能清除这些错误。'] : []),
    ...(!pagesReady ? ['原页覆盖尚未逐页明确核对（必须先成功加载原件）。'] : []),
    ...(!materialsReady || !pdfsReady ? ['请逐题查看保存版本的全部材料片段，并完成已请求 PDF 的加载。'] : []),
    ...(failedAssets.length ? [`原页或材料加载失败：${failedAssets.join('、')}，重试成功前不能确认。`] : []),
    ...(!reasonsReady ? ['每条警告都需要填写具体理由并明确勾选接受。'] : []),
    ...localIssues,
  ]

  function clearReviewChecks() {
    setReviewedPages([])
    setAcceptedWarnings({})
    setWarningReasons({})
  }
  function applyDetail(value: RegionDetailDto, replaceDraft = true) {
    if (!isRegionDetailV2(value) || value.job_id !== detail.job_id || value.revision < activeRevision.current) throw new Error('返回的清单版本不匹配，请显式刷新；本地输入未覆盖。')
    const next = v2DraftFromDetail(value)
    activeRevision.current = value.revision
    setDetail(value)
    setSavedSnapshot(snapshot(next))
    if (replaceDraft) setDraft(next)
    clearReviewChecks()
    setAssets({})
    setAssetGeneration((previous) => previous + 1)
    setRequestedPdfs([])
  }
  function changeDraft(next: RegionManifestV2Dto) {
    if (locked || (busy.current !== null && busy.current !== 'save')) return
    editVersion.current += 1
    setDraft(next)
    clearReviewChecks()
    setNotice(null)
  }
  // 只切换原页并标出定位块；不写草稿、不确认、不改变清单数据。
  function locate(blockId: string, pageNo: number) {
    setPage(pageNo)
    setFocusBlockId(blockId)
  }
  const assetStatus = useCallback((key: string, state: RegionAssetStatus) => {
    if (!active.current || activeRevision.current !== detail.revision) return
    setAssets((previous) => previous[key] === state ? previous : { ...previous, [key]: state })
    if (state === 'error' && key.startsWith('page:')) setReviewedPages((previous) => previous.filter((value) => `page:${value}` !== key))
  }, [detail.revision])

  function begin(kind: Exclude<Operation, null>): number | null {
    if (busy.current !== null) return null
    busy.current = kind
    setOperation(kind)
    setNotice(null)
    return ++request.current
  }
  function finish(ticket: number) {
    if (!active.current || ticket !== request.current) return
    busy.current = null
    setOperation(null)
  }
  const isCurrent = (ticket: number) => active.current && ticket === request.current

  async function save() {
    if (locked || localIssues.length) return
    const ticket = begin('save')
    if (ticket === null) return
    const editing = editVersion.current
    try {
      const next = await saveImportRegions(detail.job_id, detail.revision, manifestForSave(draft))
      if (!isCurrent(ticket)) return
      const unchanged = editVersion.current === editing
      applyDetail(next, unchanged)
      setNotice({ kind: 'success', text: `裁剪修订 v${next.revision} 已保存，校验结果与材料摘要以服务器为准。${unchanged ? '请重新核对原页和材料。' : '保存期间的新编辑已保留，需再次保存。'}` })
    } catch (cause) {
      if (isCurrent(ticket)) setNotice({ kind: 'error', text: regionReviewError(cause, true) })
    } finally { finish(ticket) }
  }

  async function confirm() {
    if (locked || blockers.length) return
    const ticket = begin('confirm')
    if (ticket === null) return
    try {
      const hashes: Record<string, string> = {}
      for (const q of detail.questions) {
        const hash = detail.draft_bundle_hashes[q.question_key]
        if (!hasHash(hash)) throw new Error('材料摘要为空，请先保存修订。')
        hashes[q.question_key] = hash
      }
      const result = await confirmImportRegions(detail.job_id, detail.revision, warnings, {
        evidence_hash: detail.evidence_hash,
        // 只在完整 coverage_pages 都由用户明确勾选后提交，绝不自动生成 true。
        page_reviewed: [...coverage],
        accepted_warning_reasons: Object.fromEntries(warnings.map((token) => [token, warningReasons[token]?.trim() ?? ''])),
        bundle_hashes: hashes,
      })
      if (!isCurrent(ticket)) return
      if (!result.confirmed) throw new Error('服务器尚未确认此修订，请显式刷新。')
      // 即便随后 GET 失败也保持只读，不允许在已经冻结的版本上继续编辑。
      setDetail((previous) => ({ ...previous, confirmed_revision: result.revision }))
      try {
        const next = await getImportRegions(detail.job_id)
        if (!isCurrent(ticket)) return
        applyDetail(next)
        setNotice({ kind: 'success', text: result.dispatched ? '已确认裁剪，进入视觉精识别；自动处理结束后仍需人工题目审核，未正式入库。' : '该修订已经确认，无需重复提交；仍需完成后续人工题目审核。' })
      } catch (cause) {
        if (isCurrent(ticket)) setNotice({ kind: 'error', text: `确认已提交，详情刷新失败，清单保持只读。${regionReviewError(cause)}` })
      }
    } catch (cause) {
      if (isCurrent(ticket)) setNotice({ kind: 'error', text: regionReviewError(cause, true) })
    } finally { finish(ticket) }
  }

  async function reopen() {
    const ticket = begin('reopen')
    if (ticket === null) return
    try {
      const next = await reopenImportRegions(detail.job_id, detail.revision)
      if (!isCurrent(ticket)) return
      applyDetail(next)
      setNotice({ kind: 'success', text: `已重开为修订 v${next.revision}；旧确认凭证与勾选已清除，保存与重开都不会开始识别。` })
    } catch (cause) {
      if (isCurrent(ticket)) setNotice({ kind: 'error', text: regionReviewError(cause, true) })
    } finally {
      if (isCurrent(ticket)) setDialog(null)
      finish(ticket)
    }
  }

  async function refresh() {
    const ticket = begin('refresh')
    if (ticket === null) return
    try {
      const next = await getImportRegions(detail.job_id)
      if (isCurrent(ticket)) applyDetail(next)
    } catch (cause) {
      if (isCurrent(ticket)) setNotice({ kind: 'error', text: regionReviewError(cause, true) })
    } finally {
      if (isCurrent(ticket)) setDialog(null)
      finish(ticket)
    }
  }

  return <main className="mx-auto max-w-[1680px] space-y-4 p-4 sm:p-6">
    <header className="space-y-2">
      <Link href="/imports" className="text-sm text-blue-700">返回导入中心</Link>
      <h1 className="text-2xl font-semibold">第一次裁剪审核</h1>
      <p className="text-sm text-slate-600">整卷 MinerU → 人工裁剪确认 → 视觉精识别 → 人工题目审核。自动处理结束不等于正式入库。</p>
      <p className="text-xs text-slate-500">修订 v{detail.revision} · {detail.status} · {detail.pipeline_version} · {detail.questions.length} 道题 · {locked ? '清单只读' : '可编辑'}</p>
      <details className="text-xs text-slate-500"><summary className="cursor-pointer">当前证据与确认凭证</summary>
        <p className="break-all">evidence_hash: {detail.evidence_hash || '未提供'}</p>
        <pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(detail.bundle_confirmation, null, 2)}</pre>
      </details>
    </header>
    {notice ? <p role={notice.kind === 'error' ? 'alert' : 'status'} className={`rounded-lg p-3 text-sm ${notice.kind === 'error' ? 'bg-red-50 text-red-700' : 'bg-emerald-50 text-emerald-800'}`}>{notice.text}</p> : null}
    {locked ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">已确认或处理中的清单不能直接修改。请明确重开裁剪；如已正式批准，须在导入中心显式重新处理。</p> : null}
    <nav aria-label="试卷页码" className="flex flex-wrap gap-2 rounded-xl border bg-white p-3">
      {Array.from({ length: detail.page_count }, (_, index) => index + 1).map((value) => <button type="button" key={value} aria-pressed={page === value} onClick={() => setPage(value)}
        className={`rounded border px-3 py-2 text-xs ${page === value ? 'border-blue-600 bg-blue-50 text-blue-800' : 'border-slate-200'}`}>第 {value} 页</button>)}
      <span className="self-center text-xs text-slate-500">已明确核对 {reviewedPages.length}/{coverage.length} 页</span>
    </nav>
    <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)_minmax(0,.8fr)]">
      <RegionEvidencePanel key={assetGeneration} detail={detail} draft={draft} page={page} readOnly={readOnly} reviewDisabled={readOnly || dirty || operation !== null}
        reviewed={reviewedPages.includes(page)} onReviewed={(value, checked) => {
          if (locked || dirty || operation !== null || assets[`page:${value}`] !== 'ready' || !coverage.includes(value)) return
          setReviewedPages((previous) => checked ? [...new Set([...previous, value])] : previous.filter((item) => item !== value))
        }} onAssetStatus={assetStatus} onChange={changeDraft} focusBlockId={focusBlockId} onLocate={locate} />
      <RegionManifestEditor draft={draft} blocks={detail.blocks} page={page} pageCount={detail.page_count} readOnly={readOnly} selectedKey={questionKey}
        onSelect={setSelectedKey} onChange={changeDraft} onError={(text) => setNotice({ kind: 'error', text })} />
      <RegionBundlePreview key={`${assetGeneration}:${detail.job_id}:${detail.revision}:${questionKey}:${detail.draft_bundle_hashes[questionKey] ?? ''}`}
        jobId={detail.job_id} revision={detail.revision} question={savedQuestion} hash={detail.draft_bundle_hashes[questionKey]}
        pdfRequested={requestedPdfs.includes(questionKey)} onRequestPdf={() => setRequestedPdfs((previous) => [...new Set([...previous, questionKey])])} onStatus={assetStatus} />
    </div>
    <section className="space-y-2 rounded-xl border bg-white p-4" aria-label="服务端校验结果">
      <h2 className="font-semibold">上次保存的服务端校验结果</h2>
      <p className="text-xs text-slate-500">本地修改不会清除这里的硬错误。保存后才更新 valid、errors 与材料 hash。</p>
      {!hard ? <p className="text-sm text-emerald-800">当前保存版本无硬错误。</p> : <ul className="space-y-1 text-xs text-red-700">
        {detail.hard_errors.map((issue, index) => {
          const target = locateTarget(issue, detail.page_count)
          return <li key={`hard:${index}`}>{target
            ? <button type="button" onClick={() => locate(target.blockId, target.page)} className="underline">{target.blockId} · {issue.code} · 第 {target.page} 页 · 定位到原页</button>
            : <span>{issue.block_id || '无块 ID'} · {issue.code} · 缺少可定位页码或块 ID，无法定位到原页</span>}</li>
        })}
        {serverErrors.map((issue, index) => <li key={`error:${index}`}>{issue.question_key} · {issue.code}</li>)}
        {detail.questions.filter((q) => !q.valid && !q.errors.length).map((q) => <li key={q.question_key}>{q.question_key} · 无效裁剪</li>)}
      </ul>}
    </section>
    <fieldset disabled={locked || dirty || operation !== null} className="space-y-3 rounded-xl border bg-white p-4">
      <legend className="px-1 font-semibold">逐条警告说明与接受</legend>
      {!warnings.length ? <p className="text-xs text-slate-500">当前保存版本无待接受警告。</p> : null}
      {warnings.map((token) => <div key={token} className="space-y-2 rounded border border-amber-200 bg-amber-50 p-3">
        <p className="break-all text-xs text-amber-900">{token}</p>
        <label className="grid gap-1 text-xs">请说明具体对象、原页核对结果和接受理由
          <textarea aria-label={`警告理由 ${token}`} rows={2} maxLength={200} value={warningReasons[token] ?? ''} onChange={(event) => {
            setWarningReasons((previous) => ({ ...previous, [token]: event.target.value }))
            setAcceptedWarnings((previous) => ({ ...previous, [token]: false }))
          }} className="rounded border p-2" />
        </label>
        <label className="flex gap-2 text-xs"><input type="checkbox" aria-label={`接受警告 ${token}`} checked={acceptedWarnings[token] === true} disabled={!warningReasons[token]?.trim()}
          onChange={(event) => setAcceptedWarnings((previous) => ({ ...previous, [token]: event.target.checked }))} />已按上述具体理由接受该警告</label>
      </div>)}
    </fieldset>
    <footer className="space-y-3 rounded-xl border bg-white p-4">
      {!locked && blockers.length ? <ul className="space-y-1 text-xs text-amber-900">{blockers.map((text) => <li key={text}>{text}</li>)}</ul> : null}
      <p className="text-xs text-slate-500">保存与重开不调度识别。只有确认当前修订后才冻结材料并开始视觉精识别；之后仍须第二次人工审核。</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={operation !== null} onClick={() => dirty ? setDialog('refresh') : void refresh()} className="rounded border px-3 py-2 text-sm disabled:opacity-40">刷新服务端详情</button>
        <button type="button" disabled={operation !== null || locked || localIssues.length > 0 || (!dirty && !missingHashes)} onClick={() => void save()} className="rounded border border-blue-400 px-3 py-2 text-sm text-blue-800 disabled:opacity-40">{operation === 'save' ? '保存中' : '保存修订'}</button>
        <button type="button" disabled={operation !== null || locked || blockers.length > 0} onClick={() => void confirm()} className="rounded bg-slate-950 px-4 py-2 text-sm text-white disabled:opacity-40">确认裁剪并开始视觉精识别</button>
        {locked ? <button type="button" disabled={operation !== null || detail.status === 'cancelled'} onClick={() => setDialog('reopen')} className="rounded border border-amber-400 px-3 py-2 text-sm text-amber-900 disabled:opacity-40">重开裁剪</button> : null}
      </div>
    </footer>
    <ConfirmDialog open={dialog !== null} title={dialog === 'reopen' ? '明确重开裁剪？' : '放弃未保存编辑并刷新？'}
      description={dialog === 'reopen' ? '重开将撤销旧材料确认与识别租约，载入新修订；不会重跑 MinerU 或直接开始识别。已正式批准的任务需要显式重新处理。' : '此操作会丢弃本地未保存修改、原页勾选与警告接受理由，并读取服务器最新修订。'}
      confirmLabel={dialog === 'reopen' ? '确认重开裁剪' : '放弃编辑并刷新'} busy={operation !== null}
      onCancel={() => setDialog(null)} onConfirm={dialog === 'reopen' ? reopen : refresh} />
  </main>
}

function snapshot(draft: RegionManifestV2Dto): string { return JSON.stringify(manifestForSave(draft)) }
function hasHash(value: unknown): value is string { return typeof value === 'string' && /^[a-f0-9]{64}$/i.test(value) }

function locateTarget(issue: RegionDiagnosticDto, pageCount: number): { blockId: string; page: number } | null {
  const { block_id: blockId, page_no: pageNo } = issue
  if (!blockId || typeof pageNo !== 'number' || !Number.isInteger(pageNo) || pageNo < 1 || pageNo > pageCount) return null
  return { blockId, page: pageNo }
}
