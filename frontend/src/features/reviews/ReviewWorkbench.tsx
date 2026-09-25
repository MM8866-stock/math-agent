'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import type { CandidateDto, CandidatePatchDto, ReviewBatchDto, ReviewContextDto, ReviewItemDto, ReviewListParams, ReviewPresentationDto } from '@/lib/api'
import { approveCandidate, batchReviews, getReviewContext, linkDuplicateCandidate, listReviews, rejectCandidate, updateCandidate } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { CandidateEditor, type CandidateDraft } from './CandidateEditor'
import { DuplicateDialog } from './DuplicateDialog'
import { ReviewQueue } from './ReviewQueue'
import { SourceViewer } from './SourceViewer'
import { SourceBundleViewer } from './SourceBundleViewer'
import { evidenceProblems, sourceReviewMode } from './sourceReview'


export function ReviewWorkbench() {
  const user = useCurrentUser()
  const [items, setItems] = useState<ReviewItemDto[]>([])
  const [filters, setFilters] = useState<ReviewListParams>({})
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
  const selectedIdRef = useRef<string | null>(null)
  const queueRequestRef = useRef(0)
  const contextRequestRef = useRef(0)

  const dirty = draft ? serializeDraft(draft) !== baseline : false
  const repaired = baseline !== '' && baseline !== storedBaseline

  const selectId = useCallback((candidateId: string | null) => {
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
      const nextDraft = toDraft(result.candidate, result.presentation)
      setContext(result)
      setDraft(nextDraft)
      setBaseline(serializeDraft(nextDraft))
      setStoredBaseline(serializeDraft(storedDraft(result.candidate)))
      setSubmissionDisabled(false)
    } catch (loadError) {
      if (request !== contextRequestRef.current || selectedIdRef.current !== candidateId) return
      setContext(null)
      setDraft(null)
      setError(toErrorView(loadError).message)
    } finally {
      if (request === contextRequestRef.current) setContextLoading(false)
    }
  }, [])

  const loadQueue = useCallback(async (nextFilters: ReviewListParams, openFirst = false) => {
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
      if (request !== queueRequestRef.current) return
      if (effectiveFilters !== nextFilters) setFilters(effectiveFilters)
      setItems(result.items)
      setPagination({ page: result.page, pageSize: result.page_size, total: result.total })
      const firstId = openFirst ? result.items[0]?.id ?? null : null
      selectId(firstId)
      setContext(null)
      setDraft(null)
      setBaseline('')
      setStoredBaseline('')
      if (firstId) void loadContext(firstId)
    } catch (loadError) {
      if (request === queueRequestRef.current) setError(toErrorView(loadError).message)
    } finally {
      if (request === queueRequestRef.current) setQueueLoading(false)
    }
  }, [loadContext, selectId])

  useEffect(() => {
    const timer = window.setTimeout(() => void loadQueue({}, true), 0)
    return () => {
      window.clearTimeout(timer)
      queueRequestRef.current += 1
      contextRequestRef.current += 1
    }
  }, [loadQueue])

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
    }
  }

  const requestMove = (candidateId: string | null) => {
    if (busy) return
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
  const selectedItems = useMemo(() => items.filter((item) => selectedIds.has(item.id)), [items, selectedIds])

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
    if (!batchAction || !selectedItems.length) return
    if (batchAction === 'reject' && !batchReason.trim()) return
    if (batchAction === 'delete' && selectedItems.some((item) => item.review_route !== 'required')) return
    const action = batchAction
    const count = selectedItems.length
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await batchReviews({
        action,
        items: selectedItems.map((item) => ({
          id: item.id,
          version: item.version,
          question_version: item.question_version ?? undefined,
        })),
        reason: action === 'reject' ? batchReason.trim() : undefined,
      })
      setBatchAction(null)
      setBatchReason('')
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
    if (selectedId) await loadContext(selectedId)
    setSubmissionDisabled(true)
  }

  const save = async () => {
    if (!context || !draft) return null
    const candidateId = context.candidate.id
    setBusy(true)
    setError(null)
    try {
      const candidate = await updateCandidate(candidateId, toPatch(draft, context.candidate.version))
      if (selectedIdRef.current !== candidateId) return null
      applyCandidate(candidate)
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
    if (candidate) moveTo(pendingId ?? nextId)
  }

  const finishCurrent = async () => {
    await loadQueue(filters, true)
  }

  const approve = async () => {
    if (!context) return
    const candidateId = context.candidate.id
    const questionVersion = context.formal_question?.version
    const candidate = await persistIfNeeded()
    if (!candidate || candidate.id !== candidateId) return
    if (selectedIdRef.current !== candidateId) return
    setBusy(true)
    setError(null)
    try {
      await approveCandidate(candidateId, {
        version: candidate.version,
        question_version: questionVersion,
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
    const version = context.candidate.version
    setBusy(true)
    setError(null)
    try {
      await linkDuplicateCandidate(candidateId, { version, question_id: questionId })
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
    if (!context) return
    const candidateId = context.candidate.id
    const version = context.candidate.version
    setBusy(true)
    setError(null)
    try {
      await rejectCandidate(candidateId, { version, reason })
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

  const changeFilters = (nextFilters: ReviewListParams) => {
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

  return (
    <main className="w-full p-4 sm:p-6">
      <header className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-slate-950">审核中心</h1>
          <p className="mt-1 text-sm text-slate-600">{selectedId ? '对照原卷核对题目，有误直接在编辑区修改。' : '选择题目或进行批量处理。'}</p>
        </div>
        <span className="text-sm text-slate-500">待处理 {pagination.total} 题</span>
      </header>
      {notice ? <p role="status" className="mb-3 rounded-lg bg-green-50 p-3 text-sm text-green-800">{notice}</p> : null}

      {selectedId ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <button type="button" onClick={() => requestMove(null)} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium">选择题目 · 批量处理</button>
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
                key={`${context.candidate.id}:${context.candidate.content_hash}`}
                candidateId={context.candidate.id}
                bundleHash={context.candidate.bundle_hash}
                contentHash={context.candidate.content_hash}
                problems={evidenceProblems(context.candidate.split_evidence)}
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
              const nextFilters = { ...filters, page }
              setFilters(nextFilters)
              setError(null)
              setNotice(null)
              void loadQueue(nextFilters)
            }}
            onSelect={requestMove}
            onToggle={toggleSelected}
            onToggleAll={toggleAll}
            onBatchAction={(action) => { setBatchAction(action); setBatchReason(''); setError(null) }}
          />
        </>
      )}

      {batchAction ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <section role="dialog" aria-modal="true" aria-labelledby="batch-title" className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl">
            <h2 id="batch-title" className="text-lg font-semibold text-slate-950">
              {batchAction === 'approve' ? '批量通过' : batchAction === 'reject' ? '批量拒绝' : '批量删除'} {selectedItems.length} 道题
            </h2>
            <p className="mt-3 text-sm text-slate-600">
              {batchAction === 'delete' ? '将永久删除选中的未入库候选题，此操作不可撤销。' : batchAction === 'approve' ? '将按当前题目内容逐题入库或完成复核。' : '选中题目将退出审核队列。'}
            </p>
            {error ? <p role="alert" className="mt-3 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
            {batchAction === 'reject' ? (
              <label className="mt-4 grid gap-1.5 text-sm font-medium text-slate-700">
                拒绝原因
                <textarea value={batchReason} disabled={busy} maxLength={4000} onChange={(event) => setBatchReason(event.target.value)} rows={3} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
              </label>
            ) : null}
            <div className="mt-6 flex justify-end gap-2">
              <button type="button" disabled={busy} onClick={() => setBatchAction(null)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">取消</button>
              <button type="button" disabled={busy || !selectedItems.length || (batchAction === 'reject' && !batchReason.trim())} onClick={() => void runBatch()} className={`rounded-lg px-3 py-2 text-sm font-medium text-white disabled:opacity-50 ${batchAction === 'approve' ? 'bg-slate-950' : 'bg-red-600'}`}>
                {busy ? '处理中' : batchAction === 'approve' ? '确认通过' : batchAction === 'reject' ? '确认拒绝' : '确认删除'}
              </button>
            </div>
          </section>
        </div>
      ) : null}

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
            <p className="mt-3 text-sm text-slate-600">已刷新最新数据。确认后再移动到下一题，避免覆盖他人修改。</p>
            <button type="button" onClick={() => { setConflictOpen(false); setSubmissionDisabled(false); moveTo(nextId) }} className="mt-6 w-full rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white">知道了，下一题</button>
          </section>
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
    stem: presentation?.stem_text ?? candidate.stem_text,
    options: presentation?.options ?? storedOptions(candidate.options_json),
    answer: candidate.answer_text || '',
    solution: candidate.solution_text || '',
  }
}

function storedDraft(candidate: CandidateDto): CandidateDraft {
  return toDraft(candidate)
}

function storedOptions(value: unknown) {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
}

function serializeDraft(draft: CandidateDraft) {
  return JSON.stringify(draft)
}

function toPatch(draft: CandidateDraft, version: number): CandidatePatchDto {
  const options = draft.options.map((item) => item.trim()).filter(Boolean)
  return {
    version,
    question_type: draft.questionType,
    stem_text: draft.stem,
    options_json: options.length ? options : null,
    answer_text: draft.answer || null,
    solution_text: draft.solution || null,
  }
}
