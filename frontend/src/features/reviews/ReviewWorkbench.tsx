'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import type { CandidateDto, CandidatePatchDto, ReviewContextDto, ReviewItemDto, ReviewListParams } from '@/lib/api'
import { approveCandidate, getReviewContext, linkDuplicateCandidate, listReviews, rejectCandidate, updateCandidate } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { CandidateEditor, type CandidateDraft } from './CandidateEditor'
import { DuplicateDialog } from './DuplicateDialog'
import { ReviewQueue } from './ReviewQueue'
import { SourceViewer } from './SourceViewer'


type MobileTab = 'queue' | 'source' | 'editor'

export function ReviewWorkbench() {
  const [items, setItems] = useState<ReviewItemDto[]>([])
  const [filters, setFilters] = useState<ReviewListParams>({})
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [context, setContext] = useState<ReviewContextDto | null>(null)
  const [draft, setDraft] = useState<CandidateDraft | null>(null)
  const [baseline, setBaseline] = useState('')
  const [queueLoading, setQueueLoading] = useState(true)
  const [contextLoading, setContextLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [duplicateOpen, setDuplicateOpen] = useState(false)
  const [leaveOpen, setLeaveOpen] = useState(false)
  const [pendingId, setPendingId] = useState<string | null>(null)
  const [conflictOpen, setConflictOpen] = useState(false)
  const [submissionDisabled, setSubmissionDisabled] = useState(false)
  const [mobileTab, setMobileTab] = useState<MobileTab>('editor')
  const [pagination, setPagination] = useState({ page: 1, pageSize: 20, total: 0 })
  const selectedIdRef = useRef<string | null>(null)
  const queueRequestRef = useRef(0)
  const contextRequestRef = useRef(0)

  const dirty = draft ? serializeDraft(draft) !== baseline : false

  const selectId = useCallback((candidateId: string | null) => {
    selectedIdRef.current = candidateId
    setSelectedId(candidateId)
  }, [])

  const loadContext = useCallback(async (candidateId: string) => {
    const request = ++contextRequestRef.current
    setContextLoading(true)
    try {
      const result = await getReviewContext(candidateId)
      if (request !== contextRequestRef.current || selectedIdRef.current !== candidateId) return
      const nextDraft = toDraft(result.candidate)
      setContext(result)
      setDraft(nextDraft)
      setBaseline(serializeDraft(nextDraft))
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

  const loadQueue = useCallback(async (nextFilters: ReviewListParams) => {
    const request = ++queueRequestRef.current
    setQueueLoading(true)
    try {
      const result = await listReviews(nextFilters)
      if (request !== queueRequestRef.current) return
      const nextId = result.items[0]?.id || null
      setItems(result.items)
      setPagination({ page: result.page, pageSize: result.page_size, total: result.total })
      selectId(nextId)
      if (nextId) {
        setContext(null)
        setDraft(null)
        setBaseline('')
        await loadContext(nextId)
      } else {
        setContext(null)
        setDraft(null)
        setBaseline('')
      }
    } catch (loadError) {
      if (request === queueRequestRef.current) setError(toErrorView(loadError).message)
    } finally {
      if (request === queueRequestRef.current) setQueueLoading(false)
    }
  }, [loadContext, selectId])

  useEffect(() => {
    const timer = window.setTimeout(() => void loadQueue({}), 0)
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
    setMobileTab(candidateId ? 'editor' : 'queue')
    if (candidateId) {
      setError(null)
      setContext(null)
      setDraft(null)
      setBaseline('')
      void loadContext(candidateId)
    } else {
      setContext(null)
      setDraft(null)
      setBaseline('')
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

  const handleConflict = async () => {
    setSubmissionDisabled(true)
    setConflictOpen(true)
    if (selectedId) await loadContext(selectedId)
    setSubmissionDisabled(true)
  }

  const save = async () => {
    if (!context || !draft) return null
    const candidateId = context.candidate.id
    let payload: CandidatePatchDto
    try {
      payload = toPatch(draft, context.candidate.version)
    } catch {
      setError('选项必须是合法 JSON。')
      return null
    }
    setBusy(true)
    setError(null)
    try {
      const candidate = await updateCandidate(candidateId, payload)
      if (selectedIdRef.current !== candidateId) return null
      const nextContext = { ...context, candidate }
      const nextDraft = toDraft(candidate)
      setContext(nextContext)
      setDraft(nextDraft)
      setBaseline(serializeDraft(nextDraft))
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

  const saveAndContinue = async () => {
    const candidate = await save()
    if (candidate) moveTo(pendingId ?? nextId)
  }

  const finishCurrent = async () => {
    await loadQueue(filters)
  }

  const approve = async () => {
    if (!context) return
    const candidateId = context.candidate.id
    const questionVersion = context.formal_question?.version
    const candidate = dirty ? await save() : context.candidate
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
    void loadQueue(pagedFilters)
  }

  return (
    <main className="mx-auto max-w-[1800px] p-3 sm:p-5 lg:h-screen lg:p-6">
      <header className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div><h1 className="text-2xl font-semibold text-slate-950">审核中心</h1><p className="mt-1 text-sm text-slate-600">对照来源，确认候选题后入库。</p></div>
        <span className="text-sm text-slate-500">待处理 {pagination.total} 题</span>
      </header>

      <nav aria-label="小屏审核视图" className="mb-3 grid grid-cols-3 gap-2 lg:hidden">
        {([['queue', '队列'], ['source', '来源'], ['editor', '编辑']] as const).map(([value, label]) => (
          <button key={value} type="button" onClick={() => setMobileTab(value)} className={`rounded-lg px-3 py-2 text-sm ${mobileTab === value ? 'bg-slate-950 text-white' : 'border border-slate-300 bg-white'}`}>{label}</button>
        ))}
      </nav>

      <div className="grid gap-4 lg:h-[calc(100vh-8rem)] lg:grid-cols-[minmax(16rem,0.8fr)_minmax(22rem,1.25fr)_minmax(24rem,1.35fr)]">
        <div className={mobileTab === 'queue' ? 'block' : 'hidden lg:block'}>
          <ReviewQueue
            items={items}
            selectedId={selectedId}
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
              void loadQueue(nextFilters)
            }}
            onSelect={requestMove}
          />
        </div>
        <div className={mobileTab === 'source' ? 'block' : 'hidden lg:block'}>
          {context ? <SourceViewer key={context.candidate.id} context={context} /> : <PanelPlaceholder ariaLabel="来源对照" label={contextLoading ? '正在加载来源' : '请选择候选题'} />}
        </div>
        <div className={mobileTab === 'editor' ? 'block' : 'hidden lg:block'}>
          {context && draft ? (
            <CandidateEditor
              key={context.candidate.id}
              context={context}
              draft={draft}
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
          ) : <PanelPlaceholder ariaLabel="候选题编辑" label={contextLoading ? '正在加载候选题' : error || '当前没有待审核题目'} />}
        </div>
      </div>

      {context && duplicateOpen ? <DuplicateDialog key={context.candidate.id} open context={context} busy={busy} onCancel={() => setDuplicateOpen(false)} onConfirm={(questionId) => void linkDuplicate(questionId)} /> : null}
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

function PanelPlaceholder({ ariaLabel, label }: { ariaLabel: string; label: string }) {
  return <section aria-label={ariaLabel} className="flex min-h-72 items-center justify-center rounded-xl border border-dashed border-slate-300 bg-white p-6 text-sm text-slate-500">{label}</section>
}

function toDraft(candidate: CandidateDto): CandidateDraft {
  return {
    questionType: candidate.question_type,
    stem: candidate.stem_text,
    options: candidate.options_json ? JSON.stringify(candidate.options_json, null, 2) : '',
    answer: candidate.answer_text || '',
    solution: candidate.solution_text || '',
  }
}

function serializeDraft(draft: CandidateDraft) {
  return JSON.stringify(draft)
}

function toPatch(draft: CandidateDraft, version: number): CandidatePatchDto {
  return {
    version,
    question_type: draft.questionType,
    stem_text: draft.stem,
    options_json: draft.options.trim() ? JSON.parse(draft.options) : null,
    answer_text: draft.answer || null,
    solution_text: draft.solution || null,
  }
}
