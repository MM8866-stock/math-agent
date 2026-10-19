// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/MineruRegionReview.tsx）。
/**
 * 模块职责：新版裁剪校对主界面，负责画布、清单编辑、材料预览与保存/确认/重开。
 */

'use client'

import Link from 'next/link'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  confirmImportRegions, getImportRegions, isRegionDetailV2, reopenImportRegions, saveImportRegions,
  type RegionDetailDto, type RegionDetailV2Dto, type RegionManifestV2Dto, type RegionPartRole,
} from '@/lib/api'
import { isAiExceptionReview, RULE_ASSEMBLY_STRATEGY } from '@/lib/view-models/imports'
import { BLOCK_FIELD_ASSEMBLY_VERSION } from '../MineruRegionChoice'
import type { CropNotice } from './CropReviewWorkspace'
import { RegionEvidencePanel } from './RegionEvidencePanel'
import { RegionManifestEditor } from './RegionManifestEditor'
import { RegionPageCanvas, type CanvasBox } from './RegionPageCanvas'
import { RegionQuestionList, type QuestionAction } from './RegionQuestionList'
import type { PageRect } from './regionCanvasGeometry'
import { manifestForSave } from './regionDraft'
import {
  errorCountByPage, errorLabel, invalidQuestionErrors, pageBoxes, pageSignature, placeQuestion,
  questionColor, questionLabel, questionsOnPage, ROLE_LABELS,
} from './regionReviewModel'
import {
  addManualPart, addQuestion, deletePart, deleteQuestion, mergeSelectedParts, mergeQuestion,
  splitQuestion, updateQuestionPart, v2DraftFromDetail, v2LocalIssues,
} from './regionV2Draft'
import { regionReviewError, type RegionAssetStatus } from './useRegionAsset'

type Operation = 'save' | 'confirm' | 'reopen' | 'refresh' | null
const HISTORY_LIMIT = 50

/** 渲染新版校对界面：按页组织画布、题目列表、证据面板与保存/确认操作。 */
export function MineruRegionReview({ initialDetail }: { initialDetail: RegionDetailV2Dto }) {
  const [detail, setDetail] = useState(initialDetail)
  const reuseFirst = detail.reuse_policy === 'whole-mineru-reuse-v1'
  const ruleAssembly = isAiExceptionReview(detail) && detail.recognition_strategy === RULE_ASSEMBLY_STRATEGY
  const blockFields = (reuseFirst || ruleAssembly) && detail.reuse_extraction_version === BLOCK_FIELD_ASSEMBLY_VERSION
  const confirmationNotice = ruleAssembly
    ? '已确认裁剪，按有效块角色与原文规则组装题目字段，再由 AI 仅核对与原图是否一致；正常自动通过，仅疑问转人工。不解题、不判断数学正确性、不生成答案或解析，原图没有时可留空。'
    : !reuseFirst
    ? '已确认裁剪，进入视觉精识别；识别完成后进入题目人工审核。'
    : blockFields
      ? '已确认裁剪，按有效块角色与原文组装题目字段，不调用逐题字段 LLM；完成后进入最终题目审核。'
      : detail.reuse_extraction_version === 'confirmed-spans-v1'
        ? '已确认裁剪，进入整卷结果复用与文本结构化；无法复用的题自动单题重解析一次，完成后进入第二次人工审核。'
        : '已确认裁剪，将按任务已冻结的配置继续处理；完成后仍需题目人工审核。'
  const [draft, setDraft] = useState(() => v2DraftFromDetail(initialDetail))
  const [savedSnapshot, setSavedSnapshot] = useState(() => snapshot(v2DraftFromDetail(initialDetail)))
  const [history, setHistory] = useState<RegionManifestV2Dto[]>([])
  const [page, setPage] = useState(initialDetail.coverage_pages[0] ?? 1)
  const [selectedKey, setSelectedKey] = useState('')
  const [selectedPartId, setSelectedPartId] = useState('')
  const [drawTarget, setDrawTarget] = useState<'selected' | 'new'>('new')
  const [showBlocks, setShowBlocks] = useState(false)
  const [fit, setFit] = useState<'height' | 'width'>('height')
  // 页 → 人工核对时该页片段的几何签名；签名变化（含保存后服务端重算）自动失效，需要重新核对。
  const [reviewed, setReviewed] = useState<Record<number, string>>({})
  // `${题}:${材料 hash}:${片段}`：保存版本的裁剪预览已成功显示过。
  const [viewed, setViewed] = useState<Set<string>>(() => new Set())
  const [assets, setAssets] = useState<Record<string, RegionAssetStatus>>({})
  const [acceptedWarnings, setAcceptedWarnings] = useState<Record<string, boolean>>({})
  const [warningReasons, setWarningReasons] = useState<Record<string, string>>({})
  const [notice, setNotice] = useState<CropNotice | null>(null)
  const [operation, setOperation] = useState<Operation>(null)
  const [dialog, setDialog] = useState<'reopen' | 'refresh' | 'bulk' | null>(null)
  const [advanced, setAdvanced] = useState(false)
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
  const invalid = useMemo(() => invalidQuestionErrors(detail), [detail])
  const pageErrors = useMemo(() => errorCountByPage(detail, invalid), [detail, invalid])
  const colors = useMemo(() => new Map(draft.questions.map((q, index) => [q.question_key, questionColor(index)])), [draft.questions])
  const saved = useMemo(() => new Map(detail.questions.map((q) => [q.question_key, q])), [detail.questions])
  const selectedQuestion = draft.questions.find((q) => q.question_key === selectedKey)
  const boxes = pageBoxes(draft, page, invalid, selectedKey)
  const pageQuestions = questionsOnPage(draft, page)
  const coverage = detail.coverage_pages
  const pageOk = (value: number) => reviewed[value] !== undefined && reviewed[value] === pageSignature(draft, value)
  const reviewedCount = coverage.filter(pageOk).length

  const warnings = [...new Set([...detail.warning_tokens, ...detail.low_confidence])]
  const missingHashes = detail.questions.some((q) => !hasHash(detail.draft_bundle_hashes[q.question_key]))
  const unboundErrors = [...detail.hard_errors, ...detail.diagnostics.filter((issue) => issue.severity === 'error')].filter((issue) => !issue.question_keys?.length)
  const hard = invalid.size > 0 || unboundErrors.length > 0
  const unviewed = detail.questions.filter((q) => {
    const hash = detail.draft_bundle_hashes[q.question_key]
    return !hash || !q.parts.length || q.parts.some((part) => !viewed.has(`${q.question_key}:${hash}:${part.part_id}`))
  }).length
  const failedAssets = Object.entries(assets).filter(([, state]) => state === 'error').map(([key]) => key)
  const reasonsReady = warnings.every((token) => acceptedWarnings[token] === true && (warningReasons[token]?.trim().length ?? 0) <= 200)
  const commonBlockers = [
    ...(dirty ? [`有 ${Math.max(history.length, 1)} 处修改未保存`] : []),
    ...(hard ? [`还有 ${invalid.size || unboundErrors.length} 处待修`] : []),
    ...(!dirty && missingHashes && !hard ? ['部分题目还没有裁剪预览，请先保存'] : []),
    ...(!hasHash(detail.evidence_hash) ? ['缺少证据摘要，请刷新'] : []),
    ...(failedAssets.length ? ['有原页或预览加载失败'] : []),
    ...localIssues,
  ]
  const blockers = [
    ...commonBlockers,
    ...(reviewedCount < coverage.length ? [`已核对 ${reviewedCount}/${coverage.length} 页`] : []),
    ...(!dirty && !missingHashes && unviewed ? [`${unviewed} 道题的裁剪预览尚未显示过`] : []),
    ...(!reasonsReady ? ['警告需要逐条接受'] : []),
  ]

  function applyDetail(value: RegionDetailDto, replaceDraft = true) {
    if (!isRegionDetailV2(value) || value.job_id !== detail.job_id || value.revision < activeRevision.current) throw new Error('返回的清单版本不匹配，请刷新；本地修改未覆盖。')
    const next = v2DraftFromDetail(value)
    activeRevision.current = value.revision
    setDetail(value)
    setSavedSnapshot(snapshot(next))
    if (replaceDraft) { setDraft(next); setHistory([]) }
    setAcceptedWarnings({})
    setWarningReasons({})
    setAssets((previous) => Object.fromEntries(Object.entries(previous).filter(([key]) => key.startsWith('page:'))))
  }
  function changeDraft(next: RegionManifestV2Dto) {
    if (locked || (busy.current !== null && busy.current !== 'save')) return
    editVersion.current += 1
    setHistory((previous) => [...previous.slice(-(HISTORY_LIMIT - 1)), draft])
    setDraft(next)
    setNotice(null)
  }
  const apply = (operate: () => RegionManifestV2Dto) => {
    if (readOnly) return
    try { changeDraft(operate()) } catch (cause) { setNotice({ kind: 'error', text: cause instanceof Error ? cause.message : '无法应用此修改。' }) }
  }
  const undo = useCallback(() => {
    if (locked || busy.current !== null) return
    setHistory((previous) => {
      const last = previous.at(-1)
      if (!last) return previous
      editVersion.current += 1
      setDraft(last)
      return previous.slice(0, -1)
    })
  }, [locked])
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'z' || event.shiftKey) return
      const target = event.target
      if (target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))) return
      event.preventDefault()
      undo()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [undo])

  const assetStatus = useCallback((key: string, state: RegionAssetStatus) => {
    if (!active.current) return
    setAssets((previous) => previous[key] === state ? previous : { ...previous, [key]: state })
  }, [])
  const markViewed = useCallback((key: string, hash: string, partId: string) => {
    setViewed((previous) => {
      const id = `${key}:${hash}:${partId}`
      if (previous.has(id)) return previous
      const next = new Set(previous)
      next.add(id)
      return next
    })
  }, [])

  function goPage(value: number) {
    setPage(value)
    if (!draft.questions.find((q) => q.question_key === selectedKey)?.parts.some((part) => part.page_no === value)) select(null)
  }
  function select(box: CanvasBox | null) {
    setSelectedKey(box?.questionKey ?? '')
    setSelectedPartId(box?.partId ?? '')
    if (box) setDrawTarget('selected')
  }
  function selectQuestion(key: string, partId?: string) {
    const question = draft.questions.find((q) => q.question_key === key)
    setSelectedKey(key)
    setSelectedPartId(question?.parts.find((part) => part.page_no === page && (!partId || part.part_id === partId))?.part_id ?? '')
    setDrawTarget('selected')
  }
  function markPage() {
    if (assets[`page:${page}`] !== 'ready' || !coverage.includes(page)) return
    setReviewed((previous) => ({ ...previous, [page]: pageSignature(draft, page) }))
    const next = coverage.find((value) => value > page && !pageOk(value)) ?? coverage.find((value) => value !== page && !pageOk(value))
    if (next !== undefined) goPage(next)
  }

  function commitRect(box: CanvasBox, rect: PageRect) {
    const part = draft.questions.find((q) => q.question_key === box.questionKey)?.parts.find((item) => item.part_id === box.partId)
    apply(() => updateQuestionPart(draft, box.questionKey, box.partId, {
      rect, reason: part?.reason?.trim() || autoReason(`第 ${page} 页在原页上调整 ${box.label} 的范围`),
    }))
  }
  function drawBox(rect: PageRect) {
    apply(() => {
      let next = draft
      let key = drawTarget === 'selected' && selectedQuestion ? selectedQuestion.question_key : ''
      if (!key) {
        next = addQuestion(next)
        key = next.questions.at(-1)?.question_key ?? ''
      }
      next = addManualPart(next, 'question', key, page)
      const added = next.questions.find((q) => q.question_key === key)?.parts.at(-1)
      if (!added) throw new Error('无法新建题框，请重试。')
      next = updateQuestionPart(next, key, added.part_id, { rect, reason: autoReason(`第 ${page} 页在原页上手工补框`) })
      if (drawTarget !== 'selected' || !selectedQuestion) next = placeQuestion(next, key)
      setSelectedKey(key)
      setSelectedPartId(added.part_id)
      setDrawTarget('selected')
      return next
    })
  }
  function deleteBox(box: CanvasBox) {
    const question = draft.questions.find((q) => q.question_key === box.questionKey)
    if (!question) return
    const reason = autoReason(`第 ${page} 页删除 ${box.label} 的片段`)
    apply(() => question.parts.length <= 1 ? deleteQuestion(draft, box.questionKey, reason) : deletePart(draft, box.questionKey, box.partId, reason))
    select(null)
  }
  function questionAction(action: QuestionAction, key: string) {
    const question = draft.questions.find((q) => q.question_key === key)
    if (!question) return
    const label = questionLabel(question)
    if (action === 'merge_next') apply(() => mergeQuestion(draft, key, autoReason(`把${label}与下一题合并`)))
    if (action === 'delete') { apply(() => deleteQuestion(draft, key, autoReason(`删除${label}`))); select(null) }
    if (action === 'split') {
      const part = question.parts.find((item) => item.part_id === selectedPartId) ?? question.parts.find((item) => item.page_no === page)
      if (part) apply(() => splitQuestion(draft, key, part.part_id, autoReason(`第 ${page} 页把${label}拆成两题`)))
    }
  }
  function mergeParts(key: string, partIds: string[], role: RegionPartRole) {
    apply(() => {
      const next = mergeSelectedParts(draft, key, partIds, role, autoReason(`第 ${page} 页合并 ${partIds.length} 个片段，类型为${ROLE_LABELS[role]}`))
      const previousIds = new Set(draft.questions.find((q) => q.question_key === key)?.parts.map((part) => part.part_id))
      const merged = next.questions.find((q) => q.question_key === key)?.parts.find((part) => !previousIds.has(part.part_id))
      setSelectedPartId(merged?.part_id ?? '')
      return next
    })
  }
  function renameQuestion(key: string, value: string) {
    apply(() => ({ ...draft, questions: draft.questions.map((q) => q.question_key === key ? { ...q, question_no: value || null } : q) }))
  }
  function changeRole(key: string, partId: string, role: RegionPartRole) {
    const question = draft.questions.find((q) => q.question_key === key)
    const part = question?.parts.find((item) => item.part_id === partId)
    apply(() => updateQuestionPart(draft, key, partId, { role, reason: part?.reason?.trim() || autoReason(`把${question ? questionLabel(question) : key}的片段改为${ROLE_LABELS[role]}`) }))
  }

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
      const remaining = isRegionDetailV2(next) ? invalidQuestionErrors(next).size : 0
      setNotice({ kind: 'success', text: `已保存为修订 v${next.revision}。${remaining ? `服务端仍判定 ${remaining} 道题待修。` : '服务端校验无硬错误。'}${unchanged ? '' : '保存期间的新修改已保留，需要再次保存。'}` })
    } catch (cause) {
      if (isCurrent(ticket)) setNotice({ kind: 'error', text: regionReviewError(cause, true) })
    } finally { finish(ticket) }
  }

  async function confirm(mode: 'individual' | 'bulk' = 'individual') {
    if (locked || (mode === 'bulk' ? commonBlockers.length : blockers.length)) return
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
        // bulk 不声称逐页已看；individual 仅发送用户已明确逐页核对的页码。
        page_reviewed: mode === 'bulk' ? [] : [...coverage],
        accepted_warning_reasons: Object.fromEntries(warnings.map((token) => [token, warningReasons[token]?.trim() ?? ''])),
        bundle_hashes: hashes,
      }, { confirmation_mode: mode })
      if (!isCurrent(ticket)) return
      if (!result.confirmed) throw new Error('服务器尚未确认此修订，请刷新。')
      // 即便随后 GET 失败也保持只读，不允许在已经冻结的版本上继续编辑。
      setDetail((previous) => ({ ...previous, confirmed_revision: result.revision }))
      try {
        const next = await getImportRegions(detail.job_id)
        if (!isCurrent(ticket)) return
        applyDetail(next)
        setNotice({ kind: 'success', text: result.dispatched ? confirmationNotice : '该修订已经确认过，无需重复提交。' })
      } catch (cause) {
        if (isCurrent(ticket)) setNotice({ kind: 'error', text: `确认已提交，详情刷新失败，页面保持只读。${regionReviewError(cause)}` })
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
      setReviewed({})
      setNotice({ kind: 'success', text: `已重开为修订 v${next.revision}，需要重新逐页核对；重开不会开始识别。` })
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

  const pageReady = assets[`page:${page}`] === 'ready'
  /** 本页还有保存版本判定的待修题：修好并保存前不能声称“本页没问题”。 */
  const pageBlocked = (pageErrors.get(page) ?? 0) > 0
  const selectedLabel = selectedQuestion ? questionLabel(selectedQuestion) : ''
  return <main className="mx-auto max-w-[1680px] space-y-3 p-4 pb-28 sm:px-6">
    <header className="flex flex-wrap items-center gap-x-4 gap-y-1">
      <Link href="/imports" className="text-sm text-blue-700">← 导入中心</Link>
      <h1 className="text-xl font-semibold">{ruleAssembly ? '裁剪校对（异常或重开）' : '第一次裁剪审核'}</h1>
      <span className="text-xs text-slate-500">{detail.questions.length} 道题 · {detail.page_count} 页 · 修订 v{detail.revision}{locked ? ' · 只读' : ''}</span>
      <button type="button" onClick={() => setAdvanced((value) => !value)} aria-expanded={advanced}
        className="ml-auto rounded border px-3 py-1 text-xs text-slate-600">{advanced ? '收起高级' : '高级'}</button>
    </header>
    {ruleAssembly ? <p className="rounded-lg bg-blue-50 p-3 text-sm text-blue-900">MinerU 整卷提取 → 定位裁剪 → 规则字段组装 → AI 仅图文核对；正常裁剪默认通过，此处用于异常处理或重开校对。原图没有答案或解析时可正常留空，不生成内容、不判断数学正确性。</p> : null}
    {notice ? <p role={notice.kind === 'error' ? 'alert' : 'status'} className={`rounded-lg p-3 text-sm ${notice.kind === 'error' ? 'bg-red-50 text-red-700' : 'bg-emerald-50 text-emerald-800'}`}>{notice.text}</p> : null}
    {locked ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">该裁剪已确认或正在处理，不能直接修改。需要修改时请点底部“重开裁剪”。</p> : null}

    <nav aria-label="试卷页码" className="flex flex-wrap gap-1.5">
      {Array.from({ length: detail.page_count }, (_, index) => index + 1).map((value) => {
        const errors = pageErrors.get(value) ?? 0
        const ok = pageOk(value)
        return <button type="button" key={value} aria-pressed={page === value} aria-label={`第 ${value} 页`} onClick={() => goPage(value)}
          title={`${errors ? `${errors} 道题待修` : '无待修题'}${ok ? ' · 已核对' : ''}`}
          className={`relative min-w-10 rounded border px-2.5 py-1.5 text-sm ${page === value ? 'border-blue-600 bg-blue-50 font-semibold text-blue-800' : ok ? 'border-emerald-300 bg-emerald-50 text-emerald-800' : 'border-slate-200 bg-white'}`}>
          {value}{ok ? ' ✓' : ''}
          {errors ? <span aria-hidden="true" className="absolute -right-1.5 -top-1.5 min-w-4 rounded-full bg-red-600 px-1 text-[10px] leading-4 text-white">{errors}</span> : null}
        </button>
      })}
    </nav>

    <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
      <section className="min-w-0 space-y-2" aria-label="原页裁剪">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-slate-600">
          <strong className="text-sm text-slate-900">第 {page} 页</strong>
          {!locked ? <span className="flex items-center gap-1">拖出新框：
            <select aria-label="新框归属" value={selectedQuestion ? drawTarget : 'new'} onChange={(event) => setDrawTarget(event.target.value === 'selected' ? 'selected' : 'new')}
              className="rounded border px-1.5 py-0.5">
              {selectedQuestion ? <option value="selected">加到{selectedLabel}</option> : null}
              <option value="new">作为新题</option>
            </select>
          </span> : null}
          <label className="flex items-center gap-1"><input type="checkbox" checked={showBlocks} onChange={(event) => setShowBlocks(event.target.checked)} />显示识别块</label>
          <button type="button" onClick={() => setFit((value) => value === 'height' ? 'width' : 'height')} className="rounded border px-2 py-0.5">{fit === 'height' ? '放大到页宽' : '整页显示'}</button>
          <span className="text-slate-400">拖框移动 · 拖角缩放 · 方向键微调 · Delete 删除 · ⌘/Ctrl+Z 撤销</span>
        </div>
        <RegionPageCanvas jobId={detail.job_id} page={page} declaredAspect={pageAspect(detail, page)} boxes={boxes}
          blocks={showBlocks ? detail.blocks.filter((block) => block.page_no === page) : []}
          selectedId={selectedKey && selectedPartId ? `${selectedKey}:${selectedPartId}` : ''} readOnly={readOnly} canDraw={!locked} fit={fit}
          onSelect={select} onCommit={commitRect} onDraw={drawBox} onDelete={deleteBox} onStatus={assetStatus} />
      </section>

      <aside className="space-y-3 lg:sticky lg:top-4 lg:max-h-[calc(100vh-7rem)] lg:overflow-auto" aria-label="本页题目">
        <div className="flex items-center gap-2 rounded-lg border bg-white p-3">
          <div className="text-sm">
            <p className="font-medium">本页 {pageQuestions.length} 道题{pageBlocked ? <span className="text-red-700"> · {pageErrors.get(page)} 道待修</span> : null}</p>
            <p className="text-xs text-slate-500">{pageOk(page) ? '本页已核对' : pageBlocked ? '先修好本页待修题并保存，再逐页核对' : '看过原页和右侧裁剪预览后点确认'}</p>
          </div>
          <button type="button" onClick={markPage} disabled={locked || pageBlocked || !pageReady || pageOk(page) || !coverage.includes(page)}
            className="ml-auto rounded bg-emerald-600 px-3 py-2 text-sm text-white disabled:opacity-40">本页没问题，下一页</button>
        </div>
        <RegionQuestionList jobId={detail.job_id} revision={detail.revision} page={page} questions={pageQuestions} saved={saved}
          hashes={detail.draft_bundle_hashes} invalid={invalid} colors={colors} selectedKey={selectedKey} selectedPartId={selectedPartId}
          readOnly={readOnly} isLast={(key) => draft.questions.at(-1)?.question_key === key}
          onSelect={selectQuestion} onAction={questionAction} onRename={renameQuestion} onRole={changeRole} onMerge={mergeParts} onViewed={markViewed} />
      </aside>
    </div>

    {warnings.length ? <fieldset disabled={locked || dirty || operation !== null} className="space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-3">
      <legend className="px-1 text-sm font-semibold text-amber-900">需要说明的警告（{warnings.length}）</legend>
      {warnings.map((token) => <div key={token} className="grid gap-1 text-xs">
        <p className="break-all text-amber-900">{token}</p>
        <textarea aria-label={`警告理由 ${token}`} rows={2} maxLength={200} value={warningReasons[token] ?? ''} placeholder="理由可选；对照原页后可补充说明"
          onChange={(event) => {
            setWarningReasons((previous) => ({ ...previous, [token]: event.target.value }))
            setAcceptedWarnings((previous) => ({ ...previous, [token]: false }))
          }} className="rounded border bg-white p-2" />
        <label className="flex gap-2"><input type="checkbox" aria-label={`接受警告 ${token}`} checked={acceptedWarnings[token] === true}
          onChange={(event) => setAcceptedWarnings((previous) => ({ ...previous, [token]: event.target.checked }))} />接受此警告</label>
      </div>)}
    </fieldset> : null}

    {advanced ? <section className="space-y-3 rounded-lg border border-slate-300 bg-slate-50 p-3" aria-label="高级">
      <p className="text-xs text-slate-600">低频功能：精确坐标、共享材料、块覆盖与替代块、证据追溯。拖拽等操作会自动生成修改说明，可在这里改写。</p>
      {unboundErrors.length ? <ul className="space-y-1 text-xs text-red-700">{unboundErrors.map((issue, index) =>
        <li key={`${issue.code}:${index}`}>{issue.block_id || '无块 ID'} · {errorLabel(issue.code)}{issue.page_no ? ` · 第 ${issue.page_no} 页` : ''}</li>)}</ul> : null}
      <div className="grid items-start gap-3 xl:grid-cols-2">
        <RegionManifestEditor draft={draft} blocks={detail.blocks} page={page} pageCount={detail.page_count} readOnly={readOnly}
          selectedKey={selectedKey || (pageQuestions[0]?.question_key ?? '')} onSelect={selectQuestion} onChange={changeDraft} onError={(text) => setNotice({ kind: 'error', text })} />
        <RegionEvidencePanel embedded detail={detail} draft={draft} page={page} readOnly={readOnly} reviewDisabled reviewed={false}
          onReviewed={() => undefined} onAssetStatus={assetStatus} onChange={changeDraft} focusBlockId="" onLocate={(_, value) => goPage(value)} />
      </div>
      <details className="text-xs text-slate-500"><summary className="cursor-pointer">证据与确认凭证</summary>
        <p className="break-all">evidence_hash: {detail.evidence_hash || '未提供'}</p>
        <pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(detail.bundle_confirmation, null, 2)}</pre>
      </details>
    </section> : null}

    <footer className="fixed inset-x-0 bottom-0 z-40 border-t bg-white/95 px-4 py-3 shadow-[0_-4px_12px_rgba(15,23,42,0.06)] backdrop-blur sm:px-6">
      <div className="mx-auto flex max-w-[1680px] flex-wrap items-center gap-2">
        <button type="button" onClick={undo} disabled={locked || operation !== null || !history.length} className="rounded border px-3 py-2 text-sm disabled:opacity-40">撤销</button>
        <button type="button" disabled={operation !== null || locked || localIssues.length > 0} onClick={() => void save()}
          className="rounded border border-blue-500 px-3 py-2 text-sm text-blue-800 disabled:opacity-40">{operation === 'save' ? '保存中…' : dirty ? '保存修改' : '重新校验并保存'}</button>
        <button type="button" disabled={operation !== null} onClick={() => dirty ? setDialog('refresh') : void refresh()} className="rounded border px-3 py-2 text-sm text-slate-600 disabled:opacity-40">刷新</button>
        <p className="min-w-0 flex-1 text-xs text-slate-600" aria-live="polite">
          {locked ? '已确认，裁剪只读。' : commonBlockers.length ? commonBlockers.join(' · ') : blockers.length ? `逐页确认还需：${blockers.filter((item) => !commonBlockers.includes(item)).join(' · ')}；或一键确认全部裁剪。` : '全部就绪，可以确认。'}
        </p>
        {locked ? <button type="button" disabled={operation !== null || detail.status === 'cancelled'} onClick={() => setDialog('reopen')}
          className="rounded border border-amber-400 px-3 py-2 text-sm text-amber-900 disabled:opacity-40">重开裁剪</button>
          : <>
            <button type="button" disabled={operation !== null || commonBlockers.length > 0} onClick={() => setDialog('bulk')}
              className="rounded border border-emerald-600 px-3 py-2 text-sm text-emerald-800 disabled:opacity-40">一键确认全部裁剪</button>
            <button type="button" disabled={operation !== null || blockers.length > 0} onClick={() => void confirm()}
              className="rounded bg-slate-950 px-4 py-2 text-sm text-white disabled:opacity-40">{ruleAssembly ? '确认裁剪并规则组装、图文审核' : blockFields ? '确认裁剪并组装题目字段' : reuseFirst ? '确认裁剪并开始整卷结果复用' : '确认裁剪并开始视觉精识别'}</button>
          </>}
      </div>
    </footer>
    <ConfirmDialog open={dialog !== null} title={dialog === 'reopen' ? '重开裁剪？' : dialog === 'bulk' ? '一键确认全部裁剪？' : '放弃未保存修改并刷新？'}
      description={dialog === 'reopen' ? '重开会撤销旧的材料确认与识别租约并载入新修订；不会重跑 MinerU，也不会直接开始识别。已正式批准的任务需要在导入中心显式重新处理。' : dialog === 'bulk' ? `当前试卷共 ${detail.questions.length} 题。确认后接受本次全部非硬性警告，不要求逐页或逐题预览记录；服务端仍会校验实际素材并按任务配置继续处理。` : '会丢弃本地未保存的修改和警告说明，读取服务器最新修订。'}
      confirmLabel={dialog === 'reopen' ? '确认重开裁剪' : dialog === 'bulk' ? '确认全部裁剪' : '放弃修改并刷新'} busy={operation !== null}
      onCancel={() => setDialog(null)} onConfirm={dialog === 'reopen' ? reopen : dialog === 'bulk' ? async () => { setDialog(null); await confirm('bulk') } : refresh} />
  </main>
}

function snapshot(draft: RegionManifestV2Dto): string { return JSON.stringify(manifestForSave(draft)) }
function hasHash(value: unknown): value is string { return typeof value === 'string' && /^[a-f0-9]{64}$/i.test(value) }
/** 拖拽类操作自动生成的修改说明，满足服务端对人工改动必须留痕的要求（≤80 字）。 */
function autoReason(text: string): string { return text.slice(0, 80) }
function pageAspect(detail: RegionDetailV2Dto, page: number): number {
  const size = detail.pages.find((item) => item.page_no === page)
  return size?.width && size?.height && size.width > 0 && size.height > 0 ? size.width / size.height : 3 / 4
}
