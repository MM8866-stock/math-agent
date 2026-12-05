// 模块职责：本人参考批次列表和显式创建；初次加载只读，未知提交沿用原规范载荷。

'use client'

import { useCallback, useEffect, useState } from 'react'
import { createReferenceSet, listReferenceSets } from '@/lib/api/difficulty-reference'
import { getComposerIdentity } from '@/lib/api/paper-composer'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { PendingReferencePanel } from './PendingReferencePanel'
import { ReferenceSummaryCard } from './ReferenceSummaryCard'
import type { PendingCreate } from './recovery'
import { COURSE_SCOPES, type CourseScope, type CreateReferenceResult, type ReferenceIdentity, type ReferenceList } from './types'
import { parseCreateReferenceInput } from './validation'
import { useIdentityBoundRequest } from './useIdentityBoundRequest'
import { readReferenceRecovery, useReferenceRecovery, type ReferenceRecoveryState } from './useReferenceRecovery'
import { CARD_STYLE, COURSE_LABELS, countText, IDENTITY_CHANGED, newReferenceRequestKey, PRIMARY_BUTTON, referenceFailure, SECONDARY_BUTTON, STORAGE_WARNING } from './view-models'

type PageLoad =
  | { attempt: number; kind: 'ready'; identity: ReferenceIdentity; list: ReferenceList; recovery: ReferenceRecoveryState }
  | { attempt: number; kind: 'error'; message: string }

export function ReferencePage() {
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState<PageLoad | null>(null)
  const latest = useLatestRequest()

  useEffect(() => {
    const request = latest.next()
    const abort = new AbortController()
    void (async () => {
      try {
        const identity = await getComposerIdentity(abort.signal)
        if (!request.isCurrent()) return
        const list = await listReferenceSets(1, 20, abort.signal)
        const confirmed = await getComposerIdentity(abort.signal)
        if (!request.isCurrent()) return
        if (confirmed.user_id !== identity.user_id) {
          setLoaded({ attempt, kind: 'error', message: IDENTITY_CHANGED })
          return
        }
        const recovery = readReferenceRecovery(identity.user_id)
        setLoaded({ attempt, kind: 'ready', identity, list, recovery })
      } catch (error: unknown) {
        if (request.isCurrent()) setLoaded({ attempt, kind: 'error', message: referenceFailure(error, 'read').message })
      }
    })()
    return () => { latest.invalidate(); abort.abort() }
  }, [attempt, latest])

  const invalidateIdentity = useCallback(() => {
    latest.invalidate()
    setLoaded({ attempt, kind: 'error', message: IDENTITY_CHANGED })
  }, [attempt, latest])
  const current = loaded?.attempt === attempt ? loaded : null

  if (!current) return <main className="p-4 sm:p-6"><p role="status">正在读取本人参考批次…</p></main>
  if (current.kind === 'error') return (
    <main className="space-y-4 p-4 sm:p-6">
      <h1 className="text-2xl font-semibold">难度校准</h1>
      <p role="alert" className="text-sm text-red-800">{current.message}</p>
      <button type="button" className={SECONDARY_BUTTON} onClick={() => setAttempt((value) => value + 1)}>重新读取本人参考批次</button>
    </main>
  )
  return <ReferencePageReady key={`${attempt}:${current.identity.user_id}`} identity={current.identity} initialList={current.list} initialRecovery={current.recovery} onIdentityChanged={invalidateIdentity} />
}

function ReferencePageReady({ identity, initialList, initialRecovery, onIdentityChanged }: {
  identity: ReferenceIdentity
  initialList: ReferenceList
  initialRecovery: ReferenceRecoveryState
  onIdentityChanged: () => void
}) {
  const [list, setList] = useState(initialList)
  const [course, setCourse] = useState<CourseScope | null>(null)
  const [result, setResult] = useState<CreateReferenceResult | null>(null)
  const [formError, setFormError] = useState<string | null>(null)
  const recovery = useReferenceRecovery(identity.user_id, initialRecovery)
  const requests = useIdentityBoundRequest(identity.user_id, onIdentityChanged)
  const blocked = recovery.state.pending !== null || recovery.state.invalidPending

  function postCreate(pending: PendingCreate) {
    void requests.execute((signal) => createReferenceSet(pending.body, signal), (receipt) => {
      if (!recovery.clear(pending)) return
      setResult(receipt)
      setFormError(null)
    }, 'create')
  }

  function create() {
    if (!course || blocked || requests.isBusy()) return
    try {
      const body = parseCreateReferenceInput({ request_key: newReferenceRequestKey(), course_scope: course })
      if (!body) { setFormError('请选择明确的课程范围。'); return }
      const pending = recovery.remember({ owner_id: identity.user_id, kind: 'create', body })
      if (pending.kind !== 'create') return
      setResult(null)
      setFormError(null)
      postCreate(pending)
    } catch {
      setFormError('无法建立安全的创建请求，未发送。请先核对原待办或重新读取。')
    }
  }

  function verify() {
    const pending = recovery.current().pending
    if (requests.isBusy() || pending?.kind !== 'create') return
    postCreate(pending)
  }

  function loadPage(page: number) {
    if (requests.isBusy()) return
    void requests.execute((signal) => listReferenceSets(page, 20, signal), setList, 'read')
  }

  if (!requests.identityConfirmed) return (
    <main className="space-y-3 p-4 sm:p-6">
      <p role="status">正在核对登录身份，旧批次内容暂不显示…</p>
      {requests.failure ? <p role="alert" className="text-sm text-red-800">{requests.failure.message}</p> : null}
      {!requests.busy ? <button type="button" className={SECONDARY_BUTTON} onClick={requests.revalidate}>重新核对登录身份</button> : null}
    </main>
  )
  const pending = recovery.state.pending
  const visibleHistory = list.items.filter((item) => item.id !== result?.reference_set?.id)
  return (
    <main className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
      <header>
        <h1 className="text-2xl font-semibold text-slate-900">难度校准 · 本人参考批次</h1>
        <p className="mt-2 text-sm text-amber-900">未校准；先审核约20题。人工判断用于建立开发参考，不代表已经完成校准验证。</p>
      </header>
      {recovery.state.storageUnavailable ? <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{STORAGE_WARNING}</p> : null}
      {requests.failure ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{requests.failure.message}</p> : null}
      {formError ? <p role="alert" className="text-sm text-red-800">{formError}</p> : null}
      <PendingReferencePanel pending={pending} invalidPending={recovery.state.invalidPending} busy={requests.busy} onVerify={pending?.kind === 'create' ? verify : undefined} onAbandon={() => { recovery.clear(); requests.clearFailure(); setFormError(null) }} />
      <form className={CARD_STYLE} onSubmit={(event) => { event.preventDefault(); create() }}>
        <fieldset disabled={requests.busy || blocked} className="space-y-4">
          <legend className="font-semibold text-slate-900">建立开发参考批次</legend>
          <p className="text-sm text-slate-600">从现有合格题目中覆盖抽样，目标20题；不足时保留真实题量和缺口，不放宽范围，不建立空批次。</p>
          <div className="flex flex-col gap-3 sm:flex-row sm:gap-6">
            {COURSE_SCOPES.map((scope) => (
              <label key={scope} className="inline-flex items-center gap-2 text-sm text-slate-800">
                <input type="radio" name="reference-course" checked={course === scope} onChange={() => setCourse(scope)} />
                {COURSE_LABELS[scope]}
              </label>
            ))}
          </div>
          <button type="submit" className={PRIMARY_BUTTON} disabled={!course || requests.busy || blocked}>建立约20题参考批次</button>
        </fieldset>
      </form>
      {requests.busy ? <p role="status" className="text-sm text-slate-600">正在核对请求结果，请勿重复提交…</p> : null}
      {result?.result_status === 'empty' ? <section aria-label="本次创建结果" className={CARD_STYLE}><p role="status">没有匹配的参考题，未建立空批次</p><p className="mt-2 text-sm text-slate-600">{countText(result.actual_count, result.shortfall_count)}</p></section> : null}
      {result?.reference_set ? <ReferenceSummaryCard summary={result.reference_set} primary /> : null}
      <section aria-label="本人历史参考批次" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-lg font-semibold text-slate-900">本人历史参考批次</h2>
          <button type="button" className={SECONDARY_BUTTON} disabled={requests.busy} onClick={() => loadPage(list.page)}>刷新列表</button>
        </div>
        {!visibleHistory.length ? <p className="rounded-lg bg-slate-100 p-4 text-sm text-slate-600">本页没有其他参考批次。页面载入不会自动建立批次。</p> : visibleHistory.map((summary) => <ReferenceSummaryCard key={summary.id} summary={summary} />)}
        <nav aria-label="本人批次分页" className="flex flex-wrap items-center gap-3">
          <button type="button" className={SECONDARY_BUTTON} disabled={requests.busy || list.page <= 1} onClick={() => loadPage(list.page - 1)}>上一页</button>
          <span className="text-sm text-slate-600">
            第 {list.page} / {Math.max(1, Math.ceil(list.total / Math.max(1, list.page_size)))} 页 · 共 {list.total} 条
          </span>
          <button type="button" className={SECONDARY_BUTTON} disabled={requests.busy || list.page * list.page_size >= list.total} onClick={() => loadPage(list.page + 1)}>下一页</button>
        </nav>
      </section>
    </main>
  )
}
