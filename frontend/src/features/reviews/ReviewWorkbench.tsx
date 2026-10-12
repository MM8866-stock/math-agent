// 模块职责：前端业务功能模块（frontend/src/features/reviews/ReviewWorkbench.tsx）。
/**
 * 模块职责：审核工作台，串起队列、来源对照、候选编辑与批量审核流程。
 */

'use client'

import { Keyboard, X } from 'lucide-react'
import Link from 'next/link'
import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'

import type { CandidateDto, CandidatePatchDto, ReviewBatchDto, ReviewContextDto, ReviewItemDto, ReviewListParams, ReviewPresentationDto } from '@/lib/api'
import { approveCandidate, batchReviews, getImportRegions, getReviewContext, linkDuplicateCandidate, listReviews, rejectCandidate, reopenImportRegions, updateCandidate } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { CandidateEditor, type CandidateDraft } from './CandidateEditor'
import { DuplicateDialog } from './DuplicateDialog'
import { ReviewQueue } from './ReviewQueue'
import { SourceViewer } from './SourceViewer'
import { SourceBundleViewer, type SourceReadiness } from './SourceBundleViewer'
import { evidenceProblems, reopenCropFailure, reviewTokens, sourceReviewMode } from './sourceReview'
import { reuseEvidence, completedReparseCandidateId } from './MineruReuseStatus'
import { reparseCandidate } from '@/lib/api/paper-reviews'
import { batchMaterialProblem } from './reviewMaterialGate'
import { isOptionLabel, optionBindingProblem, storedOptions, type OptionDraft } from '@/lib/question-options'

import { SingleQuestionReparseDialog } from './SingleQuestionReparseDialog'
interface BatchSnapshotItem {
  id: string
  version: number
  question_version?: number
  bundle_hash?: string
  content_hash?: string
  mode: 'legacy' | 'confirmed'
  label: string
}

type BatchCheck =
  | { status: 'checking' }
  | { status: 'blocked'; reason: string }
  | { status: 'ready'; items: BatchSnapshotItem[] }

type PaperCheck =
  | { status: 'checking'; paperId: string; title: string }
  | { status: 'blocked'; paperId: string; title: string; reason: string }
  | { status: 'ready'; paperId: string; title: string; items: BatchSnapshotItem[] }
/** 退回裁剪成功后的提示；也是「去第一次裁剪审核」入口的显示条件。 */
const REOPEN_CROP_DONE = '已退回裁剪审核，需重新确认材料并重新识别'

interface ReviewWorkbenchProps {
  initialPaperId?: string | null
  initialCandidateId?: string | null
  onExit?: () => void
}

export function ReviewWorkbench({ initialPaperId = null, initialCandidateId = null, onExit }: ReviewWorkbenchProps = {}) {
  const user = useCurrentUser()
  const [items, setItems] = useState<ReviewItemDto[]>([])
  // 从导入中心「去审核」进来时只看这一套试卷，默认仍是全部队列。
  const [filters, setFilters] = useState<ReviewListParams>(initialPaperId ? { paper_id: initialPaperId } : {})
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [batchAction, setBatchAction] = useState<ReviewBatchDto['action'] | null>(null)
  const [batchReason, setBatchReason] = useState('')
  const [notice, setNotice] = useState<string | null>(null)
  const [context, setContext] = useState<ReviewContextDto | null>(null)
  const [draft, setDraft] = useState<CandidateDraft | null>(null)
  const [baseline, setBaseline] = useState('')
  const [storedBaseline, setStoredBaseline] = useState('')
  const [queueLoading, setQueueLoading] = useState(true)
  const [contextLoading, setContextLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [duplicateOpen, setDuplicateOpen] = useState(false)
  const [leaveOpen, setLeaveOpen] = useState(false)
  const [pendingId, setPendingId] = useState<string | null>(null)
  const [conflictOpen, setConflictOpen] = useState(false)
  const [submissionDisabled, setSubmissionDisabled] = useState(false)
  const [pagination, setPagination] = useState({ page: 1, pageSize: 20, total: 0 })
  const [sourceGate, setSourceGate] = useState<{ identity: string; ready: boolean; reason: string | null }>({ identity: '', ready: false, reason: null })
  const [batchCheck, setBatchCheck] = useState<BatchCheck | null>(null)
  const [reopenJobId, setReopenJobId] = useState<string | null>(null)
  const [paperCheck, setPaperCheck] = useState<PaperCheck | null>(null)
  const [paperSubmitting, setPaperSubmitting] = useState(false)
  const [reopenedJobId, setReopenedJobId] = useState<string | null>(null)
  const [showKeyboardHelp, setShowKeyboardHelp] = useState(false)
  const selectedIdRef = useRef<string | null>(null)
  const queueRequestRef = useRef(0)
  const contextRequestRef = useRef(0)
  const batchRequestRef = useRef(0)
  const batchControllerRef = useRef<AbortController | null>(null)
  const paperRequestRef = useRef(0)
  const paperControllerRef = useRef<AbortController | null>(null)
  const paperBusyRef = useRef(false)

  const [reparseOpen, setReparseOpen] = useState<string | null>(null)
  const reparseOperation = useRef<{ key: string; id: string } | null>(null)
  const dirty = draft ? serializeDraft(draft) !== baseline : false
  const repaired = baseline !== '' && baseline !== storedBaseline
  const reparseKey = context ? `${context.candidate.id}:${context.candidate.version}:${context.candidate.bundle_hash}:${context.candidate.content_hash}` : null

  const selectId = useCallback((candidateId: string | null) => {
    setReparseOpen(null)
    selectedIdRef.current = candidateId
    setSelectedId(candidateId)
  }, [])

  const applyCandidate = useCallback((candidate: CandidateDto, presentation?: ReviewPresentationDto | null) => {
    const nextDraft = toDraft(candidate, presentation)
    const serialized = serializeDraft(nextDraft)
    setContext((current) => current && current.candidate.id === candidate.id ? { ...current, candidate, presentation: presentation ?? current.presentation } : current)
    setDraft(nextDraft)
    setBaseline(serialized)
    setStoredBaseline(presentation ? serializeDraft(storedDraft(candidate)) : serialized)
  }, [])

  const loadContext = useCallback(async (candidateId: string) => {
    const request = ++contextRequestRef.current
    setContextLoading(true)
    try {
      const result = await getReviewContext(candidateId)
      if (request !== contextRequestRef.current || selectedIdRef.current !== candidateId) return
      if (result.candidate.id !== candidateId || (initialPaperId && result.paper.id !== initialPaperId)) {
        throw new Error('题目与当前试卷不匹配，请返回本卷刷新。')
      }
      if (onExit && result.candidate.status !== 'review_required' && !(result.candidate.status === 'approved' && result.formal_question?.quality_status === 'provisional')) {
        throw new Error('题目的审核状态已变化，请返回本卷刷新；旧拒绝记录不能直接批准。')
      }
      const nextDraft = toDraft(result.candidate, result.presentation)
      setContext(result)
      setDraft(nextDraft)
      setBaseline(serializeDraft(nextDraft))
      setStoredBaseline(serializeDraft(storedDraft(result.candidate)))
      setSubmissionDisabled(false)
    } catch (loadError) {
      if (request !== contextRequestRef.current || selectedIdRef.current !== candidateId) return
      if (onExit) selectId(null)
      setContext(null)
      setDraft(null)
      setError(toErrorView(loadError).message)
    } finally {
      if (request === contextRequestRef.current) setContextLoading(false)
    }
  }, [onExit, initialPaperId, selectId])

  // 返回本次加载到的题目；被更新的请求取代或加载失败时返回 null，调用方据此决定是否还要留在工作台。
  const loadQueue = useCallback(async (nextFilters: ReviewListParams, openFirst = false, preferredId: string | null = null, requirePreferred = false): Promise<ReviewItemDto[] | null> => {
    const request = ++queueRequestRef.current
    setQueueLoading(true)
    setSelectedIds(new Set())
    try {
      let effectiveFilters = nextFilters
      let result = await listReviews(effectiveFilters)
      if (result.items.length === 0 && result.total > 0 && result.page > 1) {
        effectiveFilters = { ...nextFilters, page: Math.ceil(result.total / result.page_size) }
        result = await listReviews(effectiveFilters)
      }
      if (requirePreferred && preferredId) {
        // Paper order is not queue creation order. Search actual queue pages;
        // absence on the first page is not evidence that the clicked item is gone.
        const pages = Math.ceil(result.total / result.page_size)
        for (let page = 1; !result.items.some((item) => item.id === preferredId) && page <= pages; page += 1) {
          if (page === result.page) continue
          if (request !== queueRequestRef.current) return null
          effectiveFilters = { ...nextFilters, page }
          result = await listReviews(effectiveFilters)
        }
        if (request !== queueRequestRef.current) return null
        if (!result.items.some((item) => item.id === preferredId)) {
          selectId(null)
          setContext(null)
          setDraft(null)
          setError('指定题目已不在本卷待审队列，请返回本卷刷新。不会自动打开其他题目。')
          return null
        }
      }
      if (request !== queueRequestRef.current) return null
      if (effectiveFilters !== nextFilters) setFilters(effectiveFilters)
      setItems(result.items)
      setPagination({ page: result.page, pageSize: result.page_size, total: result.total })
      // 指定的下一题可能已被其他会话处理掉，这时落到本页第一题，不为已消失的题目请求上下文。
      const firstId = openFirst
        ? (preferredId && result.items.some((item) => item.id === preferredId) ? preferredId : result.items[0]?.id ?? null)
        : null
      selectId(firstId)
      setContext(null)
      setDraft(null)
      setBaseline('')
      setStoredBaseline('')
      if (firstId) void loadContext(firstId)
      return result.items
    } catch (loadError) {
      if (request === queueRequestRef.current) setError(toErrorView(loadError).message)
      return null
    } finally {
      if (request === queueRequestRef.current) setQueueLoading(false)
    }
  }, [loadContext, selectId])

  useEffect(() => {
    const timer = window.setTimeout(() => void loadQueue(initialPaperId ? { paper_id: initialPaperId } : {}, true, initialCandidateId, Boolean(initialCandidateId)), 0)
    return () => {
      window.clearTimeout(timer)
      queueRequestRef.current += 1
      contextRequestRef.current += 1
      paperRequestRef.current += 1
      paperControllerRef.current?.abort()
    }
  }, [loadQueue, initialPaperId, initialCandidateId])

  const moveTo = (candidateId: string | null) => {
    setLeaveOpen(false)
    setPendingId(null)
    selectId(candidateId)
    if (candidateId) {
      setError(null)
      setContext(null)
      setDraft(null)
      setBaseline('')
      setStoredBaseline('')
      void loadContext(candidateId)
    } else {
      setContext(null)
      setDraft(null)
      setBaseline('')
      setStoredBaseline('')
      onExit?.()
    }
  }

  const requestMove = (candidateId: string | null) => {
    if (busy || paperBusyRef.current || paperCheck) return
    if (candidateId === selectedId) return
    if (dirty) {
      setPendingId(candidateId)
      setLeaveOpen(true)
      return
    }
    moveTo(candidateId)
  }

  const nextId = useMemo(() => {
    const index = items.findIndex((item) => item.id === selectedId)
    if (index < 0 || items.length < 2) return null
    return items[index + 1]?.id || items[0]?.id || null
  }, [items, selectedId])
  const prevId = useMemo(() => {
    const index = items.findIndex((item) => item.id === selectedId)
    if (index < 0 || items.length < 2) return null
    return index > 0 ? items[index - 1]?.id : items[items.length - 1]?.id || null
  }, [items, selectedId])
  const selectedItems = useMemo(() => items.filter((item) => selectedIds.has(item.id)), [items, selectedIds])
  const sourceIdentity = `${context?.candidate.id ?? ''}:${context?.candidate.bundle_hash ?? ''}:${context?.candidate.content_hash ?? ''}`
  const sourceReady = sourceGate.identity === sourceIdentity && sourceGate.ready
  const sourceBlockReason = sourceGate.identity === sourceIdentity ? sourceGate.reason : null
  const reviewDecision = context ? reviewTokens(context.candidate) : null
  const approveBlockedReason = !reviewDecision || reviewDecision.kind === 'legacy'
    ? null
    : reviewDecision.kind === 'incomplete'
      ? '材料摘要不完整，不能用整卷文本代替已确认材料，也不能据此通过。'
      : dirty
        ? '还有未保存的修改，不能批准。请先保存；保存后会重新加载当前内容摘要，并保留你的编辑。'
        : sourceReady
          ? null
          : (sourceBlockReason || '确认材料没有加载完成，不能据此通过。')
  const reparsePending = context?.candidate.regeneration_status === 'queued' || context?.candidate.regeneration_status === 'running'

  // Poll status only; never replay a submitted operation or replace an unsaved draft.
  useEffect(() => {
    if (!reparsePending || dirty || busy || !context) return
    const candidateId = context.candidate.id
    let active = true
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const result = await getReviewContext(candidateId)
        if (!active || selectedIdRef.current !== candidateId) return
        const childId = completedReparseCandidateId(result.candidate.split_evidence)
        if (result.candidate.regeneration_status === 'completed' && childId) {
          await loadQueue(filters, true, childId, true)
          return
        }
        if (result.candidate.regeneration_status === 'failed') {
          applyCandidate(result.candidate)
          return
        }
      } catch (cause) {
        if (active) setError(toErrorView(cause).message)
      }
      if (active) timer = setTimeout(() => void poll(), 2000)
    }
    timer = setTimeout(() => void poll(), 2000)
    return () => { active = false; clearTimeout(timer) }
  }, [reparsePending, dirty, busy, context, filters, loadQueue, applyCandidate])

  const onSourceReadiness = useCallback((readiness: SourceReadiness) => {
    setSourceGate({ identity: sourceIdentity, ready: readiness.ready, reason: readiness.reason })
  }, [sourceIdentity])

  const beginBatch = (action: ReviewBatchDto['action']) => {
    if (paperBusyRef.current || paperCheck) return
    setBatchAction(action)
    setBatchReason('')
    setError(null)
    const request = ++batchRequestRef.current
    if (action === 'delete') {
      setBatchCheck(null)
      return
    }
    setBatchCheck({ status: 'checking' })
    const currentItems = selectedItems
    batchControllerRef.current?.abort()
    const controller = new AbortController()
    batchControllerRef.current = controller
    void (async () => {
      const created: string[] = []
      try {
        const ready: BatchSnapshotItem[] = []
        for (const item of currentItems) {
          const loaded = await getReviewContext(item.id)
          if (request !== batchRequestRef.current) return
          const decision = reviewTokens(loaded.candidate)
          const formalVersion = loaded.formal_question?.version
          const listedFormal = item.question_version ?? undefined
          const drifted = loaded.candidate.version !== item.version
            || (listedFormal !== undefined && formalVersion !== listedFormal)
          if (drifted || decision.kind === 'incomplete') {
            if (request === batchRequestRef.current) {
              setBatchCheck({
                status: 'blocked',
                reason: '有题目无法安全核对当前版本或确认材料。请逐题审核。不会自动改正文稿，也不会改用未经你确认的新版本。',
              })
            }
            return
          }
          if (action === 'approve' && decision.kind === 'confirmed') {
            // 批量通过必须和逐题审核共用同一份材料门禁：材料没加载完成就不能批量批准。
            const problem = await batchMaterialProblem(
              item.id,
              decision,
              evidenceProblems(loaded.candidate.split_evidence),
              controller.signal,
              created,
              loaded.candidate,
            )
            if (request !== batchRequestRef.current) return
            if (problem) {
              setBatchCheck({ status: 'blocked', reason: problem })
              return
            }
          }
          ready.push({
            id: item.id,
            version: loaded.candidate.version,
            ...(formalVersion !== undefined || listedFormal !== undefined ? { question_version: formalVersion ?? listedFormal } : {}),
            ...(decision.kind === 'confirmed' ? { bundle_hash: decision.bundleHash, content_hash: decision.contentHash, mode: 'confirmed' as const } : { mode: 'legacy' as const }),
            label: item.stem_text,
          })
        }
        if (request === batchRequestRef.current) setBatchCheck({ status: 'ready', items: ready })
      } catch (checkError) {
        if (request === batchRequestRef.current) {
          setBatchCheck({
            status: 'blocked',
            reason: `没能逐题核对审核版本：${toErrorView(checkError).message} 请逐题审核，不会自动提交。`,
          })
        }
      } finally {
        created.forEach((url) => URL.revokeObjectURL(url))
      }
    })()
  }

  const toggleSelected = (candidateId: string) => {
    setSelectedIds((current) => {
      const next = new Set(current)
      if (next.has(candidateId)) next.delete(candidateId)
      else next.add(candidateId)
      return next
    })
  }

  const toggleAll = () => {
    setSelectedIds(selectedItems.length === items.length ? new Set() : new Set(items.map((item) => item.id)))
  }

  const runBatch = async () => {
    if (batchAction === 'reject' && !batchReason.trim()) return
    if (!batchAction || !selectedItems.length) return
    if (batchAction === 'delete' && selectedItems.some((item) => item.review_route !== 'required')) return
    if ((batchAction === 'approve' || batchAction === 'reject') && batchCheck?.status !== 'ready') return
    const action = batchAction
    const payloadItems = action === 'delete'
      ? selectedItems.map((item) => ({
        id: item.id,
        version: item.version,
        question_version: item.question_version ?? undefined,
      }))
      : batchCheck?.status === 'ready'
        ? batchCheck.items.map((item) => ({
          id: item.id,
          version: item.version,
          ...(item.question_version !== undefined ? { question_version: item.question_version } : {}),
          ...(item.bundle_hash && item.content_hash ? { bundle_hash: item.bundle_hash, content_hash: item.content_hash } : {}),
        }))
        : []
    if (!payloadItems.length) return
    const count = payloadItems.length
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await batchReviews({
        action,
        items: payloadItems,
        reason: action === 'reject' ? batchReason.trim() : undefined,
      })
      setBatchAction(null)
      setBatchReason('')
      setBatchCheck(null)
      const nextPage = Math.min(filters.page ?? 1, Math.max(1, Math.ceil((pagination.total - count) / pagination.pageSize)))
      const nextFilters = { ...filters, page: nextPage }
      setFilters(nextFilters)
      await loadQueue(nextFilters)
      setNotice(`已${action === 'approve' ? '通过' : action === 'reject' ? '拒绝' : '删除'} ${count} 道题。`)
    } catch (batchError) {
      const view = toErrorView(batchError)
      if (view.conflict) {
        setBatchAction(null)
        setBatchReason('')
        setBatchCheck(null)
        await loadQueue(filters)
        setError('选中题目已发生变化，列表已刷新，请重新选择。')
      } else setError(view.message)
    } finally {
      setBusy(false)
    }
  }

  const handleConflict = async () => {
    setSubmissionDisabled(true)
    setConflictOpen(true)
    // 保留本地草稿及其版本；冲突响应不能用新模型建议覆盖人工输入。
  }

  const keepSavedDraft = (candidateId: string, candidate: CandidateDto, snapshot: CandidateDraft) => {
    setContext((current) => current && current.candidate.id === candidateId ? { ...current, candidate } : current)
    setDraft(snapshot)
    setBaseline(serializeDraft(snapshot))
    // 展示稿可能还没写回候选（补图和刷新都不写正文）。这里只能记候选真正存的内容，
    // 否则 persistIfNeeded 会以为已经保存，批准时就会用旧正文的版本和摘要。
    setStoredBaseline(serializeDraft(storedDraft(candidate)))
  }

  const save = async () => {
    if (!context || !draft) return null
    const candidateId = context.candidate.id
    const snapshot = draft
    const before = reviewTokens(context.candidate)
    setBusy(true)
    setError(null)
    try {
      const candidate = await updateCandidate(candidateId, toPatch(snapshot, context.candidate))
      if (selectedIdRef.current !== candidateId) return null
      if (before.kind === 'confirmed' || reviewTokens(candidate).kind === 'confirmed') keepSavedDraft(candidateId, candidate, snapshot)
      else applyCandidate(candidate)
      return candidate
    } catch (saveError) {
      if (selectedIdRef.current !== candidateId) return null
      const view = toErrorView(saveError)
      if (view.conflict) await handleConflict()
      else setError(view.message)
      return null
    } finally {
      setBusy(false)
    }
  }

  const persistIfNeeded = async () => {
    if (!context || !draft) return null
    if (serializeDraft(draft) === storedBaseline) return context.candidate
    return save()
  }

  const saveAndContinue = async () => {
    const candidate = await save()
    if (candidate) moveTo(pendingId)
  }

  // 处理完一道题后要打开的下一道：优先同卷后一题；已在列表末尾时回到前面尚未处理的题。
  const nextPendingId = () => {
    const index = items.findIndex((item) => item.id === selectedIdRef.current)
    if (index < 0) return null
    return items[index + 1]?.id ?? items[index - 1]?.id ?? null
  }

  const finishCurrent = async () => {
    // 试卷模式下继续自动下一题：还有待审题就打开下一道，本卷再没有待审题时才退回试卷概览。
    const remaining = onExit ? await loadQueue(filters, true, nextPendingId()) : await loadQueue(filters, true)
    if (onExit && remaining && remaining.length === 0) onExit()
  }

  const approve = async () => {
    if (!context || !draft) return
    const candidateId = context.candidate.id
    const decision = reviewTokens(context.candidate)
    if (decision.kind === 'incomplete') {
      setError('材料摘要不完整，不能据此通过。')
      return
    }
    // 纯图选项缺关联或配图关联到不存在的标签时阻止批准：保存可以，通过不行。
    const optionProblem = optionBindingProblem(draft.options, draft.figures)
    if (optionProblem) {
      setError(optionProblem)
      return
    }
    if (decision.kind === 'confirmed' && serializeDraft(draft) !== baseline) {
      setError('还有未保存的修改，不能批准。请先保存；保存后会重新加载当前内容摘要，并保留你的编辑。')
      return
    }
    if (decision.kind === 'confirmed' && !sourceReady) {
      setError(sourceBlockReason || '确认材料没有加载完成，不能据此通过。')
      return
    }
    const questionVersion = context.formal_question?.version
    // 展示稿可能与候选原值不同（例如已按来源原文整理），批准前必须先把它保存成当前候选，
    // 再按保存后的版本和两份摘要提交，否则批准的是用户看不到的旧内容。
    const candidate = await persistIfNeeded()
    if (!candidate || candidate.id !== candidateId) return
    if (selectedIdRef.current !== candidateId) return
    const approved = reviewTokens(candidate)
    if (approved.kind === 'incomplete') {
      setError('材料摘要不完整，不能据此通过。')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await approveCandidate(candidateId, {
        version: candidate.version,
        question_version: questionVersion,
        ...(approved.kind === 'confirmed' ? { bundle_hash: approved.bundleHash, content_hash: approved.contentHash } : {}),
      })
      if (selectedIdRef.current === candidateId) await finishCurrent()
    } catch (approveError) {
      if (selectedIdRef.current !== candidateId) return
      const view = toErrorView(approveError)
      if (view.conflict) await handleConflict()
      else setError(view.message)
    } finally {
      setBusy(false)
    }
  }

  const linkDuplicate = async (questionId: string) => {
    if (!context) return
    const candidateId = context.candidate.id
    const decision = reviewTokens(context.candidate)
    if (decision.kind === 'incomplete') {
      setError('材料摘要不完整，不能提交审核结论。')
      return
    }
    const version = context.candidate.version
    setBusy(true)
    setError(null)
    try {
      await linkDuplicateCandidate(candidateId, {
        version,
        question_id: questionId,
        ...(decision.kind === 'confirmed' ? { bundle_hash: decision.bundleHash, content_hash: decision.contentHash } : {}),
      })
      if (selectedIdRef.current !== candidateId) return
      setDuplicateOpen(false)
      await finishCurrent()
    } catch (linkError) {
      if (selectedIdRef.current !== candidateId) return
      const view = toErrorView(linkError)
      if (view.conflict) await handleConflict()
      else setError(view.message)
    } finally {
      setBusy(false)
    }
  }

  const reject = async (reason: string) => {
    if (!context || !reason.trim() || reason.trim().length > 4000) return
    const candidateId = context.candidate.id
    const decision = reviewTokens(context.candidate)
    if (decision.kind === 'incomplete') {
      setError('材料摘要不完整，不能提交审核结论。')
      return
    }
    const version = context.candidate.version
    setBusy(true)
    setError(null)
    try {
      await rejectCandidate(candidateId, {
        version,
        reason,
        ...(decision.kind === 'confirmed' ? { bundle_hash: decision.bundleHash, content_hash: decision.contentHash } : {}),
      })
      if (selectedIdRef.current === candidateId) await finishCurrent()
    } catch (rejectError) {
      if (selectedIdRef.current !== candidateId) return
      const view = toErrorView(rejectError)
      if (view.conflict) await handleConflict()
      else setError(view.message)
    } finally {
      setBusy(false)
    }
  }

  // 键盘快捷键必须调用「最新一次渲染」的处理函数。effect 的依赖里只有一个 dirty 布尔量，
  // 而 save/approve/requestMove 都闭包了完整草稿：dirty 由 false 变 true 之后继续编辑，
  // React 不会重跑 effect（Object.is(true, true)），处理器仍拿旧草稿保存 —— Ctrl+Enter 会
  // 静默丢掉最后一次编辑。useEffectEvent 让快捷键始终读到最新草稿，且按约定不进入依赖数组。
  const onShortcutSave = useEffectEvent(() => save())
  const onShortcutApprove = useEffectEvent(() => approve())
  const onShortcutMove = useEffectEvent((candidateId: string | null) => requestMove(candidateId))
  const onShortcutToggle = useEffectEvent((candidateId: string) => toggleSelected(candidateId))

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (reparseOpen) return
      const activeEl = document.activeElement
      const isInput =
        activeEl &&
        (activeEl.tagName === 'INPUT' ||
          activeEl.tagName === 'TEXTAREA' ||
          activeEl.tagName === 'SELECT' ||
          (activeEl as HTMLElement).isContentEditable)

      // Cmd+Enter 或 Ctrl+Enter：快捷保存 / 批准
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
        e.preventDefault()
        if (dirty) {
          void onShortcutSave()
        } else if (!approveBlockedReason && !busy && context) {
          void onShortcutApprove()
        }
        return
      }

      // 如果在输入框内聚焦，不拦截单键导航与勾选
      if (isInput) return

      if (e.key === 'j' || e.key === 'J' || e.key === 'ArrowDown') {
        e.preventDefault()
        if (nextId) onShortcutMove(nextId)
      } else if (e.key === 'k' || e.key === 'K' || e.key === 'ArrowUp') {
        e.preventDefault()
        if (prevId) onShortcutMove(prevId)
      } else if (e.key === 'x' || e.key === 'X') {
        e.preventDefault()
        if (selectedId) onShortcutToggle(selectedId)
      } else if (e.key === '?' || (e.shiftKey && e.key === '/')) {
        e.preventDefault()
        setShowKeyboardHelp((prev) => !prev)
      } else if (e.key === 'Escape' && showKeyboardHelp) {
        setShowKeyboardHelp(false)
      }
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [nextId, prevId, selectedId, dirty, approveBlockedReason, busy, context, showKeyboardHelp, reparseOpen])

  /**
   * 第二次审核里发现裁漏内容时的退回入口。
   *
   * 参数:
   * jobId: 这道候选所属的裁剪任务，由确认材料的受控预览路径读回。
   *
   * 返回:
   * 无；先二次确认，再读服务端当前修订号并退回，成功后才刷新队列。
   */
  const askReopenCrop = (jobId: string) => {
    if (busy) return
    if (dirty) {
      setError('还有未保存的修改。请先保存或放弃，再退回裁剪修改。')
      return
    }
    setError(null)
    setReopenJobId(jobId)
  }

  const reparse = async (configurationHash: string) => {
    if (!context || busy || dirty || reparsePending || submissionDisabled || selectedIdRef.current !== context.candidate.id) return
    const candidate = context.candidate
    const decision = reviewTokens(candidate)
    if (decision.kind !== 'confirmed') return
    if (!reparseKey || reparseOpen !== reparseKey || reparseOperation.current?.key !== reparseKey) { setReparseOpen(null); return }
    setBusy(true)
    setError(null)
    try {
      const updated = await reparseCandidate(candidate.id, { version: candidate.version, bundle_hash: decision.bundleHash, content_hash: decision.contentHash, operation_id: reparseOperation.current.id, configuration_hash: configurationHash })
      if (selectedIdRef.current !== candidate.id) return
      applyCandidate(updated)
      setReparseOpen(null)
      setNotice('仅本题已排队视觉重解析一次，其他题和人工编辑保留；完成后仍需人工审核。')
    } finally {
      setBusy(false)
    }
  }

  const reopenCrop = async () => {
    const jobId = reopenJobId
    if (!context || !jobId || busy) return
    const candidateId = context.candidate.id
    let reopened = false
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      // 先读服务端此刻的修订号再退回：拿旧修订号提交只会被拒绝，用户还会以为已经退回。
      const regions = await getImportRegions(jobId)
      await reopenImportRegions(jobId, regions.revision)
      reopened = true
    } catch (cause) {
      if (selectedIdRef.current === candidateId) {
        setReopenJobId(null)
        setError(reopenCropFailure(cause))
      }
    } finally {
      setBusy(false)
    }
    if (!reopened || selectedIdRef.current !== candidateId) return
    setReopenJobId(null)
    setReopenedJobId(jobId)
    setNotice(REOPEN_CROP_DONE)
    // 退回后这道题不再属于可审核范围：刷新队列让眼前的范围和服务端一致；
    // 刷新只影响列表，失败也不会被说成退回失败。这里不自动确认、不自动重新识别。
    await loadQueue(filters, true)
  }

  const changeFilters = (nextFilters: ReviewListParams) => {
    if (paperBusyRef.current) return
    paperRequestRef.current += 1
    paperControllerRef.current?.abort()
    setPaperCheck(null)
    if (dirty) {
      setError('请先保存或放弃当前修改，再切换筛选条件。')
      return
    }
    const pagedFilters = { ...nextFilters, page: 1 }
    setFilters(pagedFilters)
    setQueueLoading(true)
    setError(null)
    setNotice(null)
    void loadQueue(pagedFilters)
  }
  const paperId = context?.paper.id || (selectedId ? null : filters.paper_id) || null
  const paperTitle = context?.paper.paper_title || (filters.paper_id ? items.find((item) => item.paper_id === filters.paper_id)?.paper_title : null) || '本试卷'
  const closePaper = () => {
    if (paperBusyRef.current) return
    paperRequestRef.current += 1
    paperControllerRef.current?.abort()
    setPaperCheck(null)
  }
  const beginPaper = () => {
    if (busy || paperBusyRef.current || paperCheck || !paperId) return
    if (dirty) {
      setError('当前题目有未保存的修改。请先保存或放弃，再审核本卷。')
      return
    }
    const scope = paperId
    const title = paperTitle
    const ticket = ++paperRequestRef.current
    paperControllerRef.current?.abort()
    const controller = new AbortController()
    paperControllerRef.current = controller
    setError(null)
    setPaperCheck({ status: 'checking', paperId: scope, title })
    void (async () => {
      const created: string[] = []
      const current = () => ticket === paperRequestRef.current && !controller.signal.aborted
      try {
        const snapshot: ReviewItemDto[] = []
        let page = 1
        let total: number | null = null
        do {
          const result = await listReviews({ paper_id: scope, page, page_size: 100 })
          if (!current()) return
          if (total === null) total = result.total
          if (result.total !== total || result.page !== page || result.items.length > 100 || (result.total > snapshot.length && !result.items.length)) throw new Error('待审列表在读取过程中发生变化，请重新核对。')
          if (result.items.some((item) => item.paper_id !== scope || snapshot.some((seen) => seen.id === item.id))) throw new Error('待审列表范围或分页发生变化，请重新核对。')
          snapshot.push(...result.items)
          page += 1
        } while (snapshot.length < (total ?? 0))
        if (snapshot.length !== total) throw new Error('待审列表数量变化，请重新核对。')
        if (!snapshot.length) {
          setPaperCheck({ status: 'blocked', paperId: scope, title, reason: '本卷没有待审题目。' })
          return
        }
        const ready: BatchSnapshotItem[] = []
        for (const item of snapshot) {
          const loaded = await getReviewContext(item.id)
          if (!current()) return
          const decision = reviewTokens(loaded.candidate)
          const formalVersion = loaded.formal_question?.version
          if (loaded.paper.id !== scope || loaded.candidate.id !== item.id || loaded.candidate.version !== item.version ||
            (item.question_version != null && formalVersion !== item.question_version) || decision.kind === 'incomplete') {
            throw new Error('题目所属试卷、版本或材料摘要发生变化；不会自动提交。请刷新后重试。')
          }
          if (decision.kind === 'confirmed') {
            const problem = await batchMaterialProblem(item.id, decision, evidenceProblems(loaded.candidate.split_evidence), controller.signal, created, loaded.candidate)
            if (!current()) return
            if (problem) throw new Error(problem)
          }
          ready.push({ id: item.id, version: loaded.candidate.version,
            ...(formalVersion !== undefined || item.question_version != null ? { question_version: formalVersion ?? item.question_version ?? undefined } : {}),
            ...(decision.kind === 'confirmed' ? { bundle_hash: decision.bundleHash, content_hash: decision.contentHash, mode: 'confirmed' as const } : { mode: 'legacy' as const }),
            label: item.stem_text })
        }
        if (current()) setPaperCheck({ status: 'ready', paperId: scope, title, items: ready })
      } catch (cause) {
        if (current()) setPaperCheck({ status: 'blocked', paperId: scope, title, reason: toErrorView(cause).message })
      } finally {
        created.forEach((url) => URL.revokeObjectURL(url))
      }
    })()
  }

  const submitPaper = async () => {
    if (paperBusyRef.current || busy || dirty || paperCheck?.status !== 'ready' || paperCheck.paperId !== paperId) return
    const { items: snapshot, title } = paperCheck
    const ticket = paperRequestRef.current
    paperBusyRef.current = true
    setPaperSubmitting(true)
    setError(null)
    let processed = 0
    try {
      for (let offset = 0; offset < snapshot.length; offset += 100) {
        if (ticket !== paperRequestRef.current) return
        const chunk = snapshot.slice(offset, offset + 100)
        const response = await batchReviews({ action: 'approve', items: chunk.map(({ id, version, question_version, bundle_hash, content_hash }) => ({
          id, version,
          ...(question_version !== undefined ? { question_version } : {}),
          ...(bundle_hash && content_hash ? { bundle_hash, content_hash } : {}),
        })) })
        if (!Number.isInteger(response.processed) || response.processed < 0 || response.processed > chunk.length) throw new Error('服务端返回无效的处理数，结果不确定。')
        processed += response.processed
        if (response.processed !== chunk.length) throw new Error(`本批返回处理 ${response.processed} / ${chunk.length} 题，已停止。`)
      }
      if (ticket !== paperRequestRef.current) return
      setPaperCheck(null)
      setNotice(`《${title}》已通过 ${processed} 道题。`)
    } catch (cause) {
      if (ticket !== paperRequestRef.current) return
      setPaperCheck(null)
      const detail = toErrorView(cause).message
      try {
        const remaining = await listReviews({ paper_id: paperCheck.paperId, page: 1, page_size: 100 })
        if (ticket === paperRequestRef.current) setError(`已确认成功至少 ${processed} 题；当前本卷仍有 ${remaining.total} 道待审（失败请求结果不确定，不会自动重试）。${detail}`)
      } catch {
        if (ticket === paperRequestRef.current) setError(`已确认成功至少 ${processed} 题；剩余待审数暂无法获取（失败请求结果不确定，不会自动重试）。${detail}`)
      }
    } finally {
      paperBusyRef.current = false
      if (ticket === paperRequestRef.current) {
        setPaperSubmitting(false)
        await loadQueue(filters, Boolean(selectedIdRef.current))
      }
    }
  }


  const batchCopy = batchAction === 'delete'
    ? '将永久删除选中的未入库候选题，此操作不可撤销。'
    : batchCheck?.status === 'blocked'
      ? batchCheck.reason
      : batchCheck?.status === 'checking' || (batchAction === 'approve' || batchAction === 'reject') && !batchCheck
        ? '正在逐题核对当前版本和材料摘要。此过程不会修改文稿，也不会在确认前提交。'
        : batchCheck?.status === 'ready' && batchCheck.items.some((item) => item.mode === 'confirmed')
          ? '下面是刚才逐题核对到的版本和摘要。确认后只提交这份快照，不会自动改正文稿，也不会再偷偷换成更新的版本。没有确认材料摘要的题目仍沿用原来的审核。'
          : batchAction === 'approve'
            ? '将按当前题目内容逐题入库或完成复核。'
            : '选中题目将退出审核队列。'
  const batchNeedsCheck = batchAction === 'approve' || batchAction === 'reject'
  const paperFilterTitle = items[0]?.paper_title ?? context?.paper.paper_title ?? null

  return (
    <main className="w-full p-4 sm:p-6 lg:p-8">
      <header className="mb-5 flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center rounded-md bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700 ring-1 ring-inset ring-indigo-700/10">
              双门禁终审
            </span>
          </div>
          <h1 className="mt-1 text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">审核中心</h1>
          <p className="mt-1 text-sm text-slate-500">
            {context?.candidate.regenerated_from_id ? '这是按修改建议重新生成的候选题，须再次核对并审核。' : selectedId ? '对照原卷材料核验题干与公式，修改后实时保存并归档。' : '浏览待审队列或进行整卷批量通过。'}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-medium text-slate-600 border border-slate-200/60">
            待处理 {pagination.total} 题
          </span>
          <button
            type="button"
            aria-label="快捷键帮助"
            onClick={() => setShowKeyboardHelp((prev) => !prev)}
            title="按 ? 查看键盘快捷键"
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 shadow-2xs transition-colors hover:bg-slate-50 active:scale-95"
          >
            <Keyboard className="size-4 text-slate-500" />
            <span className="hidden sm:inline">快捷键</span>
            <kbd className="rounded bg-slate-100 px-1 py-0.5 text-2xs text-slate-500 font-mono">?</kbd>
          </button>
          {!onExit ? <button
            type="button"
            disabled={!paperId || busy || paperSubmitting || Boolean(paperCheck)}
            onClick={beginPaper}
            className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-2 text-sm font-medium text-white shadow-xs transition-all hover:bg-emerald-700 active:scale-95 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-emerald-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            本卷全部通过
          </button> : null}
        </div>
      </header>
      {notice ? (
        <div role="status" className="card-elevated mb-4 flex items-center justify-between rounded-xl border border-emerald-200/80 bg-emerald-50/80 p-3.5 text-sm text-emerald-800 shadow-2xs">
          <div>
            {notice}
            {reopenedJobId && notice === REOPEN_CROP_DONE ? (
              <>
                {' '}
                <Link href={`/imports/crop-review?job=${encodeURIComponent(reopenedJobId)}`} className="font-medium underline hover:text-emerald-950">
                  去第一次裁剪审核
                </Link>
              </>
            ) : null}
          </div>
        </div>
      ) : null}

      {filters.paper_id ? (
        <div className="card-elevated mb-4 flex items-center justify-between rounded-xl border border-amber-200/80 bg-amber-50/70 px-4 py-2.5 text-sm text-amber-900 shadow-2xs">
          <span>只显示{paperFilterTitle ? `《${paperFilterTitle}》` : '本试卷'}的候选题。</span>
          <button
            type="button"
            className="rounded-lg bg-white/80 px-2.5 py-1 text-xs font-semibold text-amber-950 shadow-2xs transition-colors hover:bg-white"
            onClick={() => onExit ? requestMove(null) : changeFilters({})}
          >
            {onExit ? '返回试卷概览' : '查看全部试卷'}
          </button>
        </div>
      ) : null}
      {paperCheck ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <section role="dialog" aria-modal="true" aria-labelledby="paper-approve-title" className="w-full max-w-md rounded-lg bg-white p-6 shadow-2xl">
            <h2 id="paper-approve-title" className="text-lg font-semibold text-slate-950">本卷全部通过 · 《{paperCheck.title}》</h2>
            <p className="mt-3 text-sm leading-6 text-slate-700" role={paperCheck.status === 'blocked' ? 'alert' : 'status'}>
              {paperCheck.status === 'checking' ? '正在读取本卷全部分页并核对每道题的版本和材料。' : paperCheck.status === 'blocked' ? paperCheck.reason : `本卷共有 ${paperCheck.items.length} 道待审题。确认后将按当前核对的版本分批提交，不保存当前编辑内容。`}
            </p>
            <div className="mt-6 flex justify-end gap-2">
              <button type="button" disabled={paperSubmitting} onClick={closePaper} className="rounded-lg border border-slate-300 px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50">取消</button>
              <button type="button" disabled={paperSubmitting || paperCheck.status !== 'ready'} onClick={() => void submitPaper()} className="rounded-lg bg-emerald-700 px-3 py-2 text-sm font-medium text-white focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50">{paperSubmitting ? '提交中' : '确认本卷全部通过'}</button>
            </div>
          </section>
        </div>
      ) : null}
      {selectedId ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <button type="button" onClick={() => requestMove(null)} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium">{onExit ? '返回本卷' : '选择题目 · 批量处理'}</button>
            <span className="text-xs text-slate-500">本页第 {items.findIndex((item) => item.id === selectedId) + 1} / {items.length} 题</span>
          </div>
          <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)] xl:items-start">
            {context && draft ? (
              <CandidateEditor
                key={`editor-${context.candidate.id}`}
                context={context}
                draft={draft}
                repaired={repaired}
                busy={busy}
                submissionDisabled={submissionDisabled}
                error={error}
                approveBlockedReason={approveBlockedReason}
                onDraftChange={setDraft}
                onSave={() => void save()}
                onApprove={() => void approve()}
                onDuplicate={() => setDuplicateOpen(true)}
                onReject={(reason) => void reject(reason)}
                onNext={() => requestMove(nextId)}
              />
            ) : <PanelPlaceholder label={contextLoading ? '正在加载候选题' : error || '当前没有待审核题目'} />}
            {context && sourceReviewMode(context.candidate) === 'confirmed' && context.candidate.bundle_hash && context.candidate.content_hash ? (
              <SourceBundleViewer
                key={context.candidate.id}
                candidateId={context.candidate.id}
                bundleHash={context.candidate.bundle_hash}
                contentHash={context.candidate.content_hash}
                problems={evidenceProblems(context.candidate.split_evidence)}
                figures={context.candidate.figures}
                evidence={context.candidate.split_evidence}
                onReadiness={onSourceReadiness}
                onReopenCrop={askReopenCrop}
                reopenDisabled={busy || submissionDisabled}
                onReparse={reuseEvidence(context.candidate.split_evidence) && context.candidate.status !== 'approved' ? () => {
                  if (!reparseKey) return
                  if (reparseOperation.current?.key !== reparseKey) reparseOperation.current = { key: reparseKey, id: crypto.randomUUID() }
                  setReparseOpen(reparseKey)
                } : undefined}
                reparseDisabled={busy || dirty || submissionDisabled}
                regenerationStatus={context.candidate.regeneration_status}
                regenerationError={context.candidate.regeneration_error}
              />
            ) : context && sourceReviewMode(context.candidate) === 'incomplete' ? (
              <section aria-label="确认材料对照" role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">材料摘要不完整，不能用整卷文本代替已确认材料，也不能据此通过。</section>
            ) : context ? <SourceViewer key={`source-${context.candidate.id}`} context={context} markdown={context.presentation?.markdown ?? null} /> : <PanelPlaceholder label={contextLoading ? '正在加载原卷' : '请选择候选题'} />}
          </div>
        </div>
      ) : (
        <>
          {error ? <p role="alert" className="mb-3 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
          <ReviewQueue
            items={items}
            selectedId={selectedId}
            selectedIds={selectedIds}
            canDelete={user.role === 'admin'}
            filters={filters}
            loading={queueLoading}
            busy={busy}
            page={pagination.page}
            pageSize={pagination.pageSize}
            total={pagination.total}
            onFiltersChange={changeFilters}
            onPageChange={(page) => {
              if (paperBusyRef.current) return
              paperRequestRef.current += 1
              paperControllerRef.current?.abort()
              setPaperCheck(null)
              const nextFilters = { ...filters, page }
              setFilters(nextFilters)
              setError(null)
              setNotice(null)
              void loadQueue(nextFilters)
            }}
            onSelect={requestMove}
            onToggle={toggleSelected}
            onToggleAll={toggleAll}
            onBatchAction={beginBatch}
          />
        </>
      )}

      {batchAction ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <section role="dialog" aria-modal="true" aria-labelledby="batch-title" className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl">
            <h2 id="batch-title" className="text-lg font-semibold text-slate-950">
              {batchAction === 'approve' ? '批量通过' : batchAction === 'reject' ? '批量拒绝' : '批量删除'} {selectedItems.length} 道题
            </h2>
            <div className="mt-3 space-y-2 text-sm text-slate-600">
              <p>{batchCopy}</p>
              {batchCheck?.status === 'ready' ? (
                <ul aria-label="批量核对快照" className="max-h-40 space-y-1 overflow-auto text-xs">
                  {batchCheck.items.map((item) => (
                    <li key={item.id}>
                      {item.label} · v{item.version}
                      {item.mode === 'confirmed' && item.bundle_hash && item.content_hash ? ` · 材料 ${item.bundle_hash.slice(0, 12)} · 内容 ${item.content_hash.slice(0, 12)}` : ' · 沿用原审核'}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
            {error ? <p role="alert" className="mt-3 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
            {batchAction === 'reject' ? (
              <label className="mt-4 grid gap-1.5 text-sm font-medium text-slate-700">
                拒绝原因
                <textarea value={batchReason} disabled={busy} maxLength={4000} onChange={(event) => setBatchReason(event.target.value)} rows={3} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
              </label>
            ) : null}
            <div className="mt-6 flex justify-end gap-2">
              <button type="button" disabled={busy} onClick={() => { batchRequestRef.current += 1; batchControllerRef.current?.abort(); setBatchAction(null) }} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">取消</button>
              <button type="button" disabled={busy || !selectedItems.length || (batchNeedsCheck && batchCheck?.status !== 'ready') || (batchAction === 'reject' && !batchReason.trim())} onClick={() => void runBatch()} className={`rounded-lg px-3 py-2 text-sm font-medium text-white disabled:opacity-50 ${batchAction === 'approve' ? 'bg-slate-950' : 'bg-red-600'}`}>
                {busy ? '处理中' : batchAction === 'approve' ? '确认通过' : batchAction === 'reject' ? '确认拒绝' : '确认删除'}
              </button>
            </div>
          </section>
        </div>
      ) : null}

      <ConfirmDialog
        open={reopenJobId !== null}
        title="退回裁剪修改"
        description="退回后当前确认材料会失效，已识别的候选需要重新生成：必须先回第一次裁剪审核重新确认材料，再由你显式重新开始识别。这里不会自动重跑 MinerU，也不会自动确认。"
        confirmLabel="确认退回裁剪"
        busyLabel="退回中"
        busy={busy}
        danger
        onCancel={() => { if (!busy) setReopenJobId(null) }}
        onConfirm={reopenCrop}
      />
      {context && !contextLoading && reparseOpen && reparseOpen === reparseKey && selectedId === context.candidate.id ? <SingleQuestionReparseDialog key={reparseKey} candidateId={context.candidate.id} busy={busy} onCancel={() => { if (!busy) setReparseOpen(null) }} onConfirm={reparse} /> : null}
      {context && duplicateOpen ? <DuplicateDialog key={context.candidate.id} open context={context} stem={draft?.stem} busy={busy} onCancel={() => setDuplicateOpen(false)} onConfirm={(questionId) => void linkDuplicate(questionId)} /> : null}
      {leaveOpen ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <section role="dialog" aria-modal="true" aria-labelledby="leave-title" className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl">
            <h2 id="leave-title" className="text-lg font-semibold text-slate-950">当前修改尚未保存</h2>
            <p className="mt-3 text-sm text-slate-600">保存后继续、放弃修改，或留在当前题目。</p>
            <div className="mt-6 flex flex-wrap justify-end gap-2">
              <button type="button" onClick={() => setLeaveOpen(false)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">取消</button>
              <button type="button" onClick={() => moveTo(pendingId)} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700">放弃修改</button>
              <button type="button" disabled={busy} onClick={() => void saveAndContinue()} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-50">{busy ? '保存中' : '保存并继续'}</button>
            </div>
          </section>
        </div>
      ) : null}
      {conflictOpen ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <section role="dialog" aria-modal="true" aria-labelledby="conflict-title" className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl">
            <h2 id="conflict-title" className="text-lg font-semibold text-slate-950">候选题已被其他操作更新</h2>
            <p className="mt-3 text-sm text-slate-600">已保留当前编辑内容，未用新结果覆盖。请先复制需要保留的内容；确认移动到下一题将放弃当前草稿，重新打开此题后再核对最新版本。</p>
            <button type="button" onClick={() => { setConflictOpen(false); setSubmissionDisabled(false); moveTo(nextId) }} className="mt-6 w-full rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white">知道了，下一题</button>
          </section>
        </div>
      ) : null}
      {showKeyboardHelp ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="keyboard-help-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4 backdrop-blur-xs animate-in fade-in"
        >
          <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="flex items-center gap-2">
                <Keyboard className="size-5 text-indigo-600" />
                <h3 id="keyboard-help-title" className="text-base font-semibold text-slate-900">
                  审核中心键盘快捷键
                </h3>
              </div>
              <button
                type="button"
                aria-label="关闭快捷键帮助"
                onClick={() => setShowKeyboardHelp(false)}
                className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
              >
                <X className="size-4" />
              </button>
            </div>
            <div className="mt-4 space-y-3 text-sm text-slate-600">
              <div className="flex items-center justify-between py-1">
                <span>下一道题</span>
                <span className="flex gap-1">
                  <kbd className="rounded border border-slate-200 bg-slate-100 px-2 py-0.5 font-mono text-xs">J</kbd>
                  <kbd className="rounded border border-slate-200 bg-slate-100 px-2 py-0.5 font-mono text-xs">↓</kbd>
                </span>
              </div>
              <div className="flex items-center justify-between py-1">
                <span>上一道题</span>
                <span className="flex gap-1">
                  <kbd className="rounded border border-slate-200 bg-slate-100 px-2 py-0.5 font-mono text-xs">K</kbd>
                  <kbd className="rounded border border-slate-200 bg-slate-100 px-2 py-0.5 font-mono text-xs">↑</kbd>
                </span>
              </div>
              <div className="flex items-center justify-between py-1">
                <span>勾选 / 取消勾选当前题</span>
                <kbd className="rounded border border-slate-200 bg-slate-100 px-2 py-0.5 font-mono text-xs">X</kbd>
              </div>
              <div className="flex items-center justify-between py-1">
                <span>快速保存 / 批准当前题</span>
                <kbd className="rounded border border-slate-200 bg-slate-100 px-2 py-0.5 font-mono text-xs">Cmd / Ctrl + Enter</kbd>
              </div>
              <div className="flex items-center justify-between py-1">
                <span>打开或关闭快捷键帮助</span>
                <kbd className="rounded border border-slate-200 bg-slate-100 px-2 py-0.5 font-mono text-xs">?</kbd>
              </div>
            </div>
            <p className="mt-4 border-t border-slate-100 pt-3 text-xs text-slate-400">
              注：在编辑框、下拉框聚焦打字时，单字母快捷键会自动休眠，避免干扰编辑。
            </p>
          </div>
        </div>
      ) : null}
    </main>
  )
}

function PanelPlaceholder({ label }: { label: string }) {
  return <section className="flex min-h-72 items-center justify-center rounded-xl border border-dashed border-slate-300 bg-white p-6 text-sm text-slate-500">{label}</section>
}

function toDraft(candidate: CandidateDto, presentation?: ReviewPresentationDto | null): CandidateDraft {
  return {
    questionType: presentation?.question_type || candidate.question_type,
    stem: presentation?.stem_text || candidate.stem_text,
    options: draftOptions(candidate, presentation),
    answer: candidate.answer_text || '',
    solution: candidate.solution_text || '',
    figures: candidate.figures ?? [],
  }
}

/**
 * 草稿选项的来源优先级：
 *
 * 1. 展示稿的结构化 option_entries：显式标签与空文本纯图选项原样保留；
 * 2. 展示稿只有字符串数组时，与存储条目按位配对恢复标签；长度不一致时保留文本但不猜标签；
 * 3. 展示稿为空（如纯图选项被旧展示逻辑清空）时回退到存储结构，不丢标签也不删空选项。
 */
function draftOptions(candidate: CandidateDto, presentation?: ReviewPresentationDto | null): OptionDraft[] {
  const stored = storedOptions(candidate.options_json)
  if (presentation?.option_entries?.length) {
    return presentation.option_entries.map((entry) => ({ label: isOptionLabel(entry.label) ? entry.label : null, text: entry.text }))
  }
  if (presentation?.options?.length) {
    return presentation.options.length === stored.length
      ? presentation.options.map((text, index) => ({ label: stored[index]?.label ?? null, text }))
      : presentation.options.map((text) => ({ label: null, text }))
  }
  return stored.map((option) => ({ label: option.label, text: option.text }))
}

function storedDraft(candidate: CandidateDto): CandidateDraft {
  return toDraft(candidate)
}

function serializeDraft(draft: CandidateDraft) {
  return JSON.stringify(draft)
}

function toPatch(draft: CandidateDraft, candidate: CandidateDto): CandidatePatchDto {
  // 结构化（任一选项带标签）保留标签与空文本纯图选项；旧字符串数组形态沿用文本数组。
  const anyLabeled = draft.options.some((option) => option.label !== null)
    || storedOptions(candidate.options_json).some((option) => option.label !== null)
  const legacyTexts = draft.options.map((option) => option.text.trim()).filter(Boolean)
  const optionsJson: CandidatePatchDto['options_json'] = anyLabeled
    ? {
      options: draft.options.map((option) => ({ label: option.label, text: option.text.trim() })),
    }
    : legacyTexts
  return {
    version: candidate.version,
    question_type: draft.questionType,
    stem_text: draft.stem,
    options_json: draft.options.length ? (anyLabeled || legacyTexts.length ? optionsJson : null) : null,
    answer_text: draft.answer || null,
    solution_text: draft.solution || null,
    ...(JSON.stringify(draft.figures) !== JSON.stringify(candidate.figures ?? []) ? { figures: draft.figures } : {}),
    // MinerU 候选的绑定编辑带当前两份材料摘要：保存时与材料核对，不绕过原流程门禁；
    // 保存响应按原流程刷新版本与摘要后再批准。
    ...(candidate.bundle_hash && candidate.content_hash ? { bundle_hash: candidate.bundle_hash, content_hash: candidate.content_hash } : {}),
  }
}
