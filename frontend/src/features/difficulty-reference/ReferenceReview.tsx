// 模块职责：本人参考批次逐题盲审、草稿与原请求核对；只读加载不提交，冲突改键须明确确认。

'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'
import { getReferenceSet, saveReferenceLabel } from '@/lib/api/difficulty-reference'
import { getComposerIdentity } from '@/lib/api/paper-composer'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { BlindQuestion } from './BlindQuestion'
import { PendingReferencePanel } from './PendingReferencePanel'
import { encodePending, shouldApplyLabel, type PendingLabel } from './recovery'
import { HUMAN_GRADES, type BlindEntryView, type LabelResult, type ReferenceIdentity, type ReferenceView } from './types'
import { useIdentityBoundRequest } from './useIdentityBoundRequest'
import { readReferenceRecovery, useReferenceRecovery, type ReferenceRecoveryState } from './useReferenceRecovery'
import { parseLabelInput } from './validation'
import { CARD_STYLE, COURSE_LABELS, countText, draftFromLabel, draftMatchesInput, draftsEqual, GRADE_LABELS, IDENTITY_CHANGED, latestProgress, LINK_STYLE, newReferenceRequestKey, PRIMARY_BUTTON, referenceFailure, SECONDARY_BUTTON, STORAGE_WARNING, type LabelDraft } from './view-models'

type ReviewLoad =
  | { attempt: number; kind: 'ready'; identity: ReferenceIdentity; view: ReferenceView; recovery: ReferenceRecoveryState }
  | { attempt: number; kind: 'error'; message: string }
type Drafts = Record<string, LabelDraft>
type Conflict = { requestKey: string; currentRead: boolean }
type Replacement = { original: PendingLabel; expectedVersion: number; draft: LabelDraft }

function mergeViews(current: ReferenceView, incoming: ReferenceView): ReferenceView {
  if (current.reference_set.id !== incoming.reference_set.id
    || current.reference_set.content_hash !== incoming.reference_set.content_hash
    || current.entries.length !== incoming.entries.length) throw new Error('参考内容与已读批次不一致')
  const entries = incoming.entries.map((entry, index) => {
    const previous = current.entries[index]
    if (!previous || previous.id !== entry.id || previous.position !== entry.position) {
      throw new Error('参考条目与已读批次不一致')
    }
    return entry.label_version >= previous.label_version ? entry : previous
  })
  return { reference_set: incoming.reference_set, entries, progress: latestProgress(entries) }
}

function applyReceipt(current: ReferenceView, result: LabelResult): ReferenceView {
  const entries = current.entries.map((entry) => entry.id === result.entry_id
    && shouldApplyLabel(entry.label_version, result.label.version)
    ? { ...entry, label_version: result.label.version, latest_label: result.label }
    : entry)
  // 历史回执的 progress 属于当时修订，不覆盖当前已读的更高版本。
  return { ...current, entries, progress: latestProgress(entries) }
}

function updateDrafts(previous: ReferenceView, next: ReferenceView, drafts: Drafts, savedRequest: PendingLabel | null, heldRequest: PendingLabel | null): Drafts {
  return Object.fromEntries(next.entries.map((entry) => {
    const old = previous.entries.find((item) => item.id === entry.id)
    const draft = drafts[entry.id] ?? draftFromLabel(old?.latest_label ?? null)
    const unchanged = draftsEqual(draft, draftFromLabel(old?.latest_label ?? null))
    const saved = savedRequest?.body.entry_id === entry.id && draftMatchesInput(draft, savedRequest.body)
    const held = heldRequest?.body.entry_id === entry.id
    return [entry.id, (unchanged && !held) || saved ? draftFromLabel(entry.latest_label) : draft]
  }))
}

export function ReferenceReview({ setId }: { setId: string }) {
  // 切换父批次时同步卸载旧身份、正文和草稿，不等待副作用清理。
  return <ReferenceReviewLoader key={setId} setId={setId} />
}

function ReferenceReviewLoader({ setId }: { setId: string }) {
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState<ReviewLoad | null>(null)
  const latest = useLatestRequest()

  useEffect(() => {
    const request = latest.next()
    const abort = new AbortController()
    void (async () => {
      try {
        const identity = await getComposerIdentity(abort.signal)
        if (!request.isCurrent()) return
        const view = await getReferenceSet(setId, abort.signal)
        const confirmed = await getComposerIdentity(abort.signal)
        if (!request.isCurrent()) return
        if (identity.user_id !== confirmed.user_id) {
          setLoaded({ attempt, kind: 'error', message: IDENTITY_CHANGED })
          return
        }
        setLoaded({ attempt, kind: 'ready', identity, view, recovery: readReferenceRecovery(identity.user_id) })
      } catch (error: unknown) {
        if (request.isCurrent()) setLoaded({ attempt, kind: 'error', message: referenceFailure(error, 'read').message })
      }
    })()
    return () => { latest.invalidate(); abort.abort() }
  }, [attempt, latest, setId])

  const invalidateIdentity = useCallback(() => {
    latest.invalidate()
    setLoaded({ attempt, kind: 'error', message: IDENTITY_CHANGED })
  }, [attempt, latest])
  const current = loaded?.attempt === attempt ? loaded : null

  if (!current) return <main className="p-4 sm:p-6"><p role="status">正在读取本人参考批次…</p></main>
  if (current.kind === 'error') return (
    <main className="space-y-4 p-4 sm:p-6">
      <h1 className="text-2xl font-semibold">本人参考批次盲审</h1>
      <p role="alert" className="text-sm text-red-800">{current.message}</p>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={SECONDARY_BUTTON} onClick={() => setAttempt((value) => value + 1)}>重新读取本人参考批次</button>
        <Link href="/difficulty-calibration" className={LINK_STYLE}>返回本人批次</Link>
      </div>
    </main>
  )
  return <ReferenceReviewReady key={`${attempt}:${current.identity.user_id}`} setId={setId} identity={current.identity} initialView={current.view} initialRecovery={current.recovery} onIdentityChanged={invalidateIdentity} />
}

function ReferenceReviewReady({ setId, identity, initialView, initialRecovery, onIdentityChanged }: {
  setId: string
  identity: ReferenceIdentity
  initialView: ReferenceView
  initialRecovery: ReferenceRecoveryState
  onIdentityChanged: () => void
}) {
  const [view, setView] = useState(initialView)
  const viewRef = useRef(initialView)
  const [selectedId, setSelectedId] = useState(initialView.entries[0]?.id ?? '')
  const [drafts, setDrafts] = useState<Drafts>(() => Object.fromEntries(initialView.entries.map((entry) => [entry.id, draftFromLabel(entry.latest_label)])))
  const [conflict, setConflict] = useState<Conflict | null>(null)
  const [replacement, setReplacement] = useState<Replacement | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [formError, setFormError] = useState<string | null>(null)
  const recovery = useReferenceRecovery(identity.user_id, initialRecovery)
  const requests = useIdentityBoundRequest(identity.user_id, onIdentityChanged)
  const entry = view.entries.find((item) => item.id === selectedId)
  const pending = recovery.state.pending
  const labelPending = pending?.kind === 'label' && pending.set_id === setId ? pending : null
  const blocked = pending !== null || recovery.state.invalidPending

  function install(next: ReferenceView, saved: PendingLabel | null = null) {
    const previous = viewRef.current
    viewRef.current = next
    setView(next)
    const held = recovery.current().pending
    const heldLabel = held?.kind === 'label' && held.set_id === setId ? held : null
    setDrafts((current) => updateDrafts(previous, next, current, saved, heldLabel))
  }

  function post(pendingLabel: PendingLabel) {
    if (pendingLabel.set_id !== setId || requests.isBusy()) return
    setNotice(null)
    setFormError(null)
    void requests.execute(async (signal) => {
      const result = await saveReferenceLabel(setId, pendingLabel.body, signal)
      if (!draftMatchesInput(draftFromLabel(result.label), pendingLabel.body)) throw new Error('标注回执与原请求不一致')
      let fresh: ReferenceView | null = null
      let refreshFailed = false
      try {
        fresh = mergeViews(viewRef.current, await getReferenceSet(setId, signal))
      } catch {
        refreshFailed = true
      }
      return { result, fresh, refreshFailed }
    }, ({ result, fresh, refreshFailed }) => {
      if (!recovery.clear(pendingLabel)) return
      const previous = viewRef.current
      const oldEntry = previous.entries.find((item) => item.id === pendingLabel.body.entry_id)
      const newerAlreadyRead = (oldEntry?.label_version ?? 0) > result.label.version
      const accepted = applyReceipt(previous, result)
      const next = fresh ? mergeViews(accepted, fresh) : accepted
      const latestEntry = next.entries.find((item) => item.id === pendingLabel.body.entry_id)
      const savedDraft = !newerAlreadyRead && latestEntry?.label_version === result.label.version ? pendingLabel : null
      install(next, savedDraft)
      setConflict(null)
      setReplacement(null)
      setNotice((newerAlreadyRead
        ? '原请求已核对，当前修订较新；未用旧回执覆盖当前标签或草稿。'
        : `已保存修订 ${result.label.version}，人工判断仍只作为开发参考。`)
        + (refreshFailed ? ' 最新进度读取失败，请显式读取当前修订。' : ''))
    }, 'label', (failure) => {
      if (failure.conflict) setConflict({ requestKey: pendingLabel.body.request_key, currentRead: false })
    })
  }

  function makeBody(target: BlindEntryView, draft: LabelDraft, key: string) {
    return parseLabelInput({
      request_key: key,
      entry_id: target.id,
      content_hash: viewRef.current.reference_set.content_hash,
      expected_version: target.label_version,
      grade: draft.grade,
      reason: draft.reason,
      contaminated: draft.contaminated,
      content_error: draft.content_error,
      solution_conflict: draft.solution_conflict,
    })
  }

  function save() {
    if (!entry || requests.isBusy() || recovery.current().pending || recovery.current().invalidPending) return
    const draft = drafts[entry.id] ?? draftFromLabel(entry.latest_label)
    if (!draft.grade || Array.from(draft.reason.trim()).length > 600) {
      setFormError('请选择人工难度，理由去除首尾空格后最多600字。')
      return
    }
    try {
      const body = makeBody(entry, draft, newReferenceRequestKey())
      if (!body) { setFormError('标注内容无效，未发送；请核对人工判断和理由。'); return }
      const normalized = recovery.remember({ owner_id: identity.user_id, kind: 'label', set_id: setId, body })
      if (normalized.kind !== 'label') return
      setConflict(null)
      setReplacement(null)
      post(normalized)
    } catch {
      setFormError('无法建立安全的标注请求，未发送。请先核对或明确放弃原待办。')
    }
  }

  function readCurrent() {
    if (requests.isBusy()) return
    setReplacement(null)
    void requests.execute(async (signal) => mergeViews(viewRef.current, await getReferenceSet(setId, signal)), (next) => {
      install(next)
      const original = recovery.current().pending
      setConflict((previous) => previous && original?.kind === 'label'
        && original.set_id === setId && original.body.request_key === previous.requestKey
        ? { ...previous, currentRead: true } : previous)
      setNotice('已读取当前修订；人工草稿与原请求仍保留，新请求须另行确认。')
    }, 'read')
  }

  function prepareReplacement() {
    const original = recovery.current().pending
    if (!entry || requests.isBusy() || original?.kind !== 'label' || original.set_id !== setId
      || original.body.entry_id !== entry.id || !conflict?.currentRead || conflict.requestKey !== original.body.request_key) return
    const body = makeBody(entry, drafts[entry.id] ?? draftFromLabel(entry.latest_label), original.body.request_key)
    if (!body) { setFormError('请选择人工难度，理由去除首尾空格后最多600字。'); return }
    setFormError(null)
    setReplacement({ original, expectedVersion: entry.label_version, draft: {
      grade: body.grade,
      reason: body.reason,
      contaminated: body.contaminated,
      content_error: body.content_error,
      solution_conflict: body.solution_conflict,
    } })
  }

  function confirmReplacement() {
    if (!entry || !replacement || requests.isBusy()) return
    const currentPending = recovery.current().pending
    if (!currentPending || encodePending(currentPending) !== encodePending(replacement.original)
      || entry.id !== replacement.original.body.entry_id || entry.label_version !== replacement.expectedVersion) {
      setReplacement(null)
      setFormError('当前修订或原待办已变化，未发送新请求；请重新读取。')
      return
    }
    try {
      const body = makeBody(entry, replacement.draft, newReferenceRequestKey())
      if (!body) throw new Error('新标注请求无效')
      const normalized = recovery.replace(replacement.original, { owner_id: identity.user_id, kind: 'label', set_id: setId, body })
      if (normalized.kind !== 'label') return
      setReplacement(null)
      setConflict(null)
      post(normalized)
    } catch {
      setFormError('无法建立新修订请求，未发送；原待办仍保留，请重新核对。')
    }
  }

  function select(id: string) {
    if (requests.isBusy()) return
    setSelectedId(id)
    setReplacement(null)
    setFormError(null)
  }

  function changeDraft(next: LabelDraft) {
    if (!entry || requests.isBusy()) return
    setDrafts((current) => ({ ...current, [entry.id]: next }))
    setReplacement(null)
    setFormError(null)
  }

  if (!requests.identityConfirmed) return (
    <main className="space-y-3 p-4 sm:p-6">
      <p role="status">正在核对登录身份，旧题文和待办暂不显示…</p>
      {requests.failure ? <p role="alert" className="text-sm text-red-800">{requests.failure.message}</p> : null}
      {!requests.busy ? <button type="button" className={SECONDARY_BUTTON} onClick={requests.revalidate}>重新核对登录身份</button> : null}
    </main>
  )
  if (!entry) return <main className="p-4 sm:p-6"><p role="alert">参考批次没有可显示条目，请重新读取本人批次。</p><Link className={LINK_STYLE} href="/difficulty-calibration">返回本人批次</Link></main>
  const draft = drafts[entry.id] ?? draftFromLabel(entry.latest_label)
  const canReplace = labelPending?.body.entry_id === entry.id && conflict?.currentRead
    && conflict.requestKey === labelPending.body.request_key
  const index = view.entries.findIndex((item) => item.id === entry.id)

  return (
    <main className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
      <header className="space-y-2">
        <Link className={LINK_STYLE} href="/difficulty-calibration">返回本人批次</Link>
        <h1 className="text-2xl font-semibold text-slate-900">本人参考批次 · 逐题盲审</h1>
        <p className="text-sm text-slate-700">{COURSE_LABELS[view.reference_set.course_scope]} · {countText(view.reference_set.actual_count, view.reference_set.shortfall_count)}</p>
        <p className="text-sm text-amber-900">未校准；先审核约20题。这里只记录本人判断，不执行模型分析、留出验证或发布。</p>
      </header>
      <section aria-label="最新已读审核进度" className="flex flex-wrap gap-x-6 gap-y-2 rounded-lg bg-slate-100 p-4 text-sm text-slate-700">
        <span>已审核 {view.progress.reviewed} / {view.progress.total}</span>
        <span>未审核 {view.progress.unreviewed}</span>
        <span>可开发 {view.progress.usable_development}</span>
        <span>需复核 {view.progress.review_required}</span>
      </section>
      {recovery.state.storageUnavailable ? <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{STORAGE_WARNING}</p> : null}
      {requests.failure ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{requests.failure.message}</p> : null}
      {notice ? <p role="status" className="rounded-lg bg-blue-50 p-3 text-sm text-blue-900">{notice}</p> : null}
      {formError ? <p role="alert" className="text-sm text-red-800">{formError}</p> : null}
      <PendingReferencePanel pending={pending} invalidPending={recovery.state.invalidPending} busy={requests.busy} onVerify={labelPending ? () => post(labelPending) : undefined} onAbandon={() => { recovery.clear(); requests.clearFailure(); setConflict(null); setReplacement(null); setNotice('已放弃跟踪原请求，不会撤销可能已经提交的修订。'); setFormError(null) }} />
      {labelPending && labelPending.body.entry_id !== entry.id ? <button type="button" className={SECONDARY_BUTTON} disabled={requests.busy} onClick={() => select(labelPending.body.entry_id)}>查看待核对题目</button> : null}
      <nav aria-label="参考题目序号" className="flex flex-wrap gap-2">
        {view.entries.map((item) => <button key={item.id} type="button" disabled={requests.busy} aria-current={item.id === entry.id ? 'step' : undefined} className={item.id === entry.id ? PRIMARY_BUTTON : SECONDARY_BUTTON} onClick={() => select(item.id)} aria-label={`第 ${item.position} 题${item.latest_label ? '，已审核' : '，未审核'}`}>{item.position}{item.latest_label ? ' ✓' : ''}</button>)}
      </nav>
      <section aria-label="参考题盲审" className="space-y-5">
      <BlindQuestion key={entry.id} setId={setId} entry={entry} />
      <form className={`${CARD_STYLE} space-y-4`} onSubmit={(event) => { event.preventDefault(); save() }}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-lg font-semibold text-slate-900">本题人工判断</h2>
          <p className="text-sm text-slate-600">当前修订 {entry.label_version}</p>
        </div>
        {entry.latest_label ? <details className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm">
          <summary className="cursor-pointer font-medium text-slate-700">查看最近已保存判断（与当前草稿独立）</summary>
          <div className="mt-3 space-y-2 text-slate-700">
            <p>最近保存：{GRADE_LABELS[entry.latest_label.grade]} · {entry.latest_label.disposition === 'review_required' ? '需复核' : '仅可作开发参考'}</p>
            <p className="whitespace-pre-wrap">已保存理由：{entry.latest_label.reason || '未填写理由'}</p>
            <p>判断污染：{entry.latest_label.contaminated ? '是' : '否'}；内容错误：{entry.latest_label.content_error ? '是' : '否'}；解析冲突：{entry.latest_label.solution_conflict ? '是' : '否'}</p>
          </div>
        </details> : null}
        <fieldset disabled={requests.busy} className="space-y-4">
          <legend className="text-sm font-medium text-slate-800">人工难度</legend>
          <div className="flex flex-wrap gap-5">{HUMAN_GRADES.map((grade) => <label key={grade} className="inline-flex items-center gap-2 text-sm"><input type="radio" name={`reference-grade-${entry.id}`} checked={draft.grade === grade} onChange={() => changeDraft({ ...draft, grade })} />{GRADE_LABELS[grade]}</label>)}</div>
          <label className="block text-sm font-medium text-slate-800">理由（可选，最多600字）<textarea rows={4} value={draft.reason} onChange={(event) => changeDraft({ ...draft, reason: event.target.value })} className="mt-2 block w-full rounded-lg border border-slate-300 p-3 font-normal text-slate-900 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-100" /></label>
          <p className="text-xs text-slate-500">去除首尾空格后 {Array.from(draft.reason.trim()).length} / 600 字</p>
          <div className="space-y-2 text-sm">
            <label className="flex items-center gap-2"><input type="checkbox" checked={draft.contaminated} onChange={(event) => changeDraft({ ...draft, contaminated: event.target.checked })} />做过此题或已知结论，存在判断污染</label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={draft.content_error} onChange={(event) => changeDraft({ ...draft, content_error: event.target.checked })} />题目内容、选项或配图有误</label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={draft.solution_conflict} onChange={(event) => changeDraft({ ...draft, solution_conflict: event.target.checked })} />答案或解析有冲突</label>
          </div>
          <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">“不确定”或任一问题标记均需要复核，不会按“中等”或可用开发题处理。</p>
          <div className="flex flex-wrap gap-3">
            <button type="submit" className={PRIMARY_BUTTON} disabled={requests.busy || blocked || !draft.grade || Array.from(draft.reason.trim()).length > 600}>保存本题标注</button>
            <button type="button" className={SECONDARY_BUTTON} disabled={requests.busy} onClick={readCurrent}>读取当前修订（保留草稿）</button>
            {canReplace ? <button type="button" className={SECONDARY_BUTTON} disabled={requests.busy} onClick={prepareReplacement}>按当前修订准备新请求</button> : null}
          </div>
          {blocked ? <p className="text-xs text-amber-900">原请求尚待核对；可以编辑草稿，但不会用草稿自动替换原请求或发送另一标注。</p> : null}
        </fieldset>
      </form>
      </section>
      {replacement ? <section role="alert" className="space-y-3 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950">
        <h2 className="font-semibold">确认追加新修订</h2>
        <p>原请求可能已提交。确认后将停止跟踪原键，按当前修订 {replacement.expectedVersion} 建立一个新请求；不会撤销已有标注。</p>
        <p>本次判断：{replacement.draft.grade ? GRADE_LABELS[replacement.draft.grade] : '未选择'}</p>
        <p className="whitespace-pre-wrap">本次理由：{replacement.draft.reason || '未填写理由'}</p>
        <div className="flex flex-wrap gap-3"><button type="button" className={PRIMARY_BUTTON} disabled={requests.busy} onClick={confirmReplacement}>确认用新键提交当前草稿</button><button type="button" className={SECONDARY_BUTTON} disabled={requests.busy} onClick={() => setReplacement(null)}>取消，保留原请求</button></div>
      </section> : null}
      <nav aria-label="逐题盲审翻页" className="flex flex-wrap items-center justify-between gap-3">
        <button type="button" className={SECONDARY_BUTTON} disabled={requests.busy || index <= 0} onClick={() => { const previous = view.entries[index - 1]; if (previous) select(previous.id) }}>上一题</button>
        <span className="text-sm text-slate-600">当前第 {entry.position} / {view.entries.length} 题；切题保留本页草稿，不自动保存。</span>
        <button type="button" className={SECONDARY_BUTTON} disabled={requests.busy || index >= view.entries.length - 1} onClick={() => { const next = view.entries[index + 1]; if (next) select(next.id) }}>下一题</button>
      </nav>
    </main>
  )
}
