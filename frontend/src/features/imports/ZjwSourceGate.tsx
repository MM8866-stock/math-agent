import { Pause, Play, RefreshCw, ShieldCheck } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'

import { checkZjwSession } from '@/lib/api/settings'
import type { ZjwSessionDto } from '@/lib/api/types'
import { getZjwSourceGate, updateZjwSourceGate, type ZjwSourceGateDto } from '@/lib/api/zjw-source-gate'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { usePolling } from '@/lib/hooks/usePolling'
import { toErrorView } from '@/lib/view-models/errors'

const SESSION_LABEL: Record<ZjwSessionDto['status'], string> = {
  valid: '有效', expired: '已失效', restricted: '受限', pending: '待确认', unconfigured: '未配置',
}

const button = 'inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors enabled:active:scale-95 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-50 motion-reduce:transition-none'

export function ZjwSourceGate({ isAdmin }: { isAdmin: boolean }) {
  const [gate, setGate] = useState<ZjwSourceGateDto | null>(null)
  const [remaining, setRemaining] = useState(0)
  const [confirmed, setConfirmed] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [refreshing, setRefreshing] = useState(true)
  const [saving, setSaving] = useState(false)
  const [checking, setChecking] = useState(false)
  const [session, setSession] = useState<{ ok: boolean, text: string } | null>(null)
  const latest = useLatestRequest()
  const pending = useRef<'read' | 'write' | null>(null)

  const applyGate = useCallback((next: ZjwSourceGateDto) => {
    setGate(next)
    setRemaining(Math.ceil(next.retry_after_seconds))
    setError('')
    if (next.reason !== 'restricted' || next.retry_after_seconds > 0) setConfirmed(null)
  }, [])

  const refresh = useCallback(async () => {
    if (pending.current) return
    pending.current = 'read'
    const request = latest.next()
    try {
      const next = await getZjwSourceGate()
      if (request.isCurrent()) applyGate(next)
      return true
    } catch (cause) {
      if (request.isCurrent()) {
        setGate(null)
        setConfirmed(null)
        setError(`读取采集状态失败。${toErrorView(cause).message}`)
      }
      return false
    } finally {
      if (request.isCurrent()) {
        pending.current = null
        setRefreshing(false)
      }
    }
  }, [applyGate, latest])

  useEffect(() => {
    const timer = window.setTimeout(() => void refresh(), 0)
    return () => {
      window.clearTimeout(timer)
      latest.invalidate()
      pending.current = null
    }
  }, [latest, refresh])
  usePolling(true, refresh, { intervalMs: 15_000 })

  useEffect(() => {
    if (!gate?.retry_after_seconds) return
    const deadline = Date.now() + gate.retry_after_seconds * 1000
    const timer = window.setInterval(() => {
      const seconds = Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
      setRemaining(seconds)
      if (!seconds) window.clearInterval(timer)
    }, 1000)
    return () => window.clearInterval(timer)
  }, [gate])

  const restricted = gate?.reason === 'restricted'
  const blocked = refreshing || saving || (gate?.paused && remaining > 0) || (restricted && confirmed !== gate?.revision)

  async function changeGate() {
    if (!isAdmin || !gate || blocked || pending.current === 'write') return
    // 写入使正在途中的轮询失效，写入结束前也不再发起读取。
    pending.current = 'write'
    const request = latest.next()
    setSaving(true)
    setConfirmed(null)
    setNotice('')
    try {
      const next = await updateZjwSourceGate(gate.paused ? 'resume' : 'pause', gate.revision)
      if (request.isCurrent()) applyGate(next)
    } catch (cause) {
      if (!request.isCurrent()) return
      const status = (cause as { response?: { status?: number } } | null)?.response?.status
      pending.current = null
      setGate(null)
      setRefreshing(true)
      setNotice(status === 409
        ? '采集状态已变化或仍需等待，请核对最新状态后再操作。'
        : `未能确认操作结果。${toErrorView(cause).message}`)
      await refresh()
    } finally {
      if (request.isCurrent()) pending.current = null
      setSaving(false)
    }
  }

  async function checkLogin() {
    if (checking) return
    setChecking(true)
    setSession(null)
    try {
      const result = await checkZjwSession()
      const text = `组卷网登录状态：${SESSION_LABEL[result.status]}。${result.reason ?? ''}`
      setSession({ ok: result.status === 'valid' && !result.reason, text })
    } catch (cause) {
      setSession({ ok: false, text: `检测组卷网登录状态失败。${toErrorView(cause).message}` })
    } finally {
      setChecking(false)
      // 检测遇到限流或校验页会自动暂停采集，立即读回开关状态。
      setRefreshing(true)
      void refresh()
    }
  }

  const label = !gate ? (error ? '状态未知' : '正在读取…')
    : !gate.paused ? '已开启' : restricted ? '来源受限，已自动暂停' : '已手动暂停'
  const ActionIcon = gate?.paused ? Play : Pause
  return (
    <section
      aria-label="组卷网全局采集"
      className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3 text-sm ${gate?.paused
        ? 'border-amber-200 bg-amber-50/90' : 'border-slate-200 bg-white'}`}
    >
      <div className="min-w-0 flex-auto basis-80 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="font-semibold text-slate-900">组卷网全局采集</h2>
          <span role="status" className={`rounded-md px-2 py-0.5 text-xs font-medium ${!gate
            ? 'bg-slate-100 text-slate-700' : gate.paused ? 'bg-amber-100 text-amber-900' : 'bg-emerald-50 text-emerald-800'}`}>
            {label}
          </span>
          {gate?.paused && remaining > 0 ? <span className="text-xs text-amber-900 tabular-nums">还需等待 {remaining} 秒，不会自动恢复</span> : null}
        </div>
        {gate ? <p className="text-xs leading-5 text-slate-600">
          {gate.paused
            ? '恢复后，等待中的任务按原计划继续。不会重试失败条目，也不会恢复单独暂停的批次。'
            : '暂停后，所有批次都将停止采集新的试卷页和列表页，已开始处理的试卷会继续完成。'}
        </p> : null}
        {!isAdmin ? <p className="text-xs text-slate-600">如需暂停或恢复采集，请联系管理员。</p> : null}
        {isAdmin && restricted && gate ? (
          <label className="flex items-center gap-2 text-sm text-amber-950">
            <input
              type="checkbox"
              className="size-4 accent-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
              disabled={remaining > 0 || saving || refreshing}
              checked={confirmed === gate.revision}
              onChange={(event) => setConfirmed(event.target.checked ? gate.revision : null)}
            />
            已确认组卷网可正常访问
          </label>
        ) : null}
        {notice || error ? <p role="alert" className="text-sm text-rose-700">{notice}{error}</p> : null}
        {session ? (
          <p role="status" className={`text-sm ${session.ok ? 'text-emerald-800' : 'text-rose-700'}`}>{session.text}</p>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {error ? (
          <button
            type="button"
            className={`${button} border border-slate-300 bg-white text-slate-700 enabled:hover:bg-slate-50`}
            disabled={refreshing || saving}
            onClick={() => {
              setRefreshing(true)
              setNotice('')
              void refresh()
            }}
          >
            <RefreshCw aria-hidden="true" className={`size-3.5 ${refreshing ? 'motion-safe:animate-spin' : ''}`} />
            重试读取
          </button>
        ) : null}
        {isAdmin ? (
          <button
            type="button"
            className={`${button} border border-slate-300 bg-white text-slate-700 enabled:hover:bg-slate-50`}
            disabled={checking}
            onClick={() => void checkLogin()}
          >
            <ShieldCheck aria-hidden="true" className={`size-3.5 ${checking ? 'motion-safe:animate-pulse' : ''}`} />
            {checking ? '检测中…' : '立即检测登录状态'}
          </button>
        ) : null}
        {isAdmin && gate ? (
          <button
            type="button"
            className={`${button} bg-slate-900 text-white enabled:hover:bg-slate-700`}
            disabled={blocked}
            onClick={changeGate}
          >
            <ActionIcon aria-hidden="true" className="size-4" />
            {saving ? '提交中…' : gate.paused ? '恢复采集' : '暂停采集'}
          </button>
        ) : null}
      </div>
    </section>
  )
}
