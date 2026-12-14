'use client'

import { useCallback, useEffect, useRef, useState } from 'react'

import {
  cancelZjwLogin,
  checkZjwSession,
  clearZjwCredentials,
  getZjwSession,
  renewZjwSession,
  saveZjwCredentials,
  startZjwLogin,
  type ZjwCredentialsUpsertDto,
  type ZjwSessionDto,
} from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'

import { ZjwCredentialsDialog } from './ZjwCredentialsDialog'
import { ZjwSessionMaintenance } from './ZjwSessionMaintenance'
import { ZjwWebLoginDialog } from './ZjwWebLoginDialog'

const LOGIN_POLL_INTERVAL_MS = 1500
const SESSION_REFRESH_MS = 60_000

const STATUS: Record<ZjwSessionDto['status'], { label: string; color: string }> = {
  valid: { label: '有效', color: 'bg-emerald-50 text-emerald-800' },
  expired: { label: '已失效', color: 'bg-red-50 text-red-700' },
  restricted: { label: '访问受限', color: 'bg-amber-50 text-amber-800' },
  pending: { label: '待检测', color: 'bg-slate-100 text-slate-700' },
  unconfigured: { label: '未配置', color: 'bg-slate-100 text-slate-700' },
}

export function ZjwSessionSettings({ loginPollIntervalMs = LOGIN_POLL_INTERVAL_MS }: { loginPollIntervalMs?: number } = {}) {
  const user = useCurrentUser()
  if (user.role !== 'admin') return null
  return <ZjwSessionCard key={user.id} loginPollIntervalMs={loginPollIntervalMs} />
}

const MAX_LOGIN_POLL_RETRIES = 4

function ZjwSessionCard({ loginPollIntervalMs }: { loginPollIntervalMs: number }) {
  const [session, updateSession] = useState<ZjwSessionDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [checking, setChecking] = useState(false)
  const [renewing, setRenewing] = useState(false)
  const [startingLogin, setStartingLogin] = useState(false)
  const [pollStalled, setPollStalled] = useState(false)
  const [pollRetryNonce, setPollRetryNonce] = useState(0)
  const [credentialsOpen, setCredentialsOpen] = useState(false)
  const [loadAttempt, setLoadAttempt] = useState(0)
  const actionInProgress = useRef(false)
  const refreshRequest = useRef<AbortController | null>(null)
  const [refreshFailed, setRefreshFailed] = useState(false)
  const [now, setNow] = useState(Date.now)
  const setSession = useCallback((next: ZjwSessionDto) => {
    updateSession(next)
    setNow(Date.now())
    setRefreshFailed(false)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void getZjwSession(controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setSession(result)
      })
      .catch((cause) => {
        if (!controller.signal.aborted) setError(`读取登录态失败。${toErrorView(cause).message}`)
      })
    return () => controller.abort()
  }, [loadAttempt, setSession])

  const canManage = Boolean(session?.configured && session.owner_matches)
  const interactiveLoginStatus = canManage ? session?.interactive_login_status ?? 'idle' : 'idle'
  const loginWindowRunning = interactiveLoginStatus === 'running'

  useEffect(() => {
    if (!loginWindowRunning) return
    const controller = new AbortController()
    let timerId: number | null = null
    let disposed = false
    let consecutiveFailures = 0

    const poll = async () => {
      try {
        const next = await getZjwSession(controller.signal)
        if (disposed || controller.signal.aborted) return
        consecutiveFailures = 0
        setError(null)
        setPollStalled(false)
        setSession(next)
        if ((next.interactive_login_status ?? 'idle') === 'running') {
          timerId = window.setTimeout(() => void poll(), loginPollIntervalMs)
        } else if (next.interactive_login_status === 'succeeded' && next.status === 'valid') {
          setNotice('组卷网网页登录成功，登录态已保存并更新为有效。')
        }
      } catch (cause) {
        if (disposed || controller.signal.aborted) return
        consecutiveFailures += 1
        if (consecutiveFailures <= MAX_LOGIN_POLL_RETRIES) {
          const backoffMs = loginPollIntervalMs * Math.min(2 ** (consecutiveFailures - 1), 8)
          setError(`读取登录窗口状态暂时失败，正在重试（${consecutiveFailures}/${MAX_LOGIN_POLL_RETRIES}）。${toErrorView(cause).message}`)
          timerId = window.setTimeout(() => void poll(), backoffMs)
        } else {
          setPollStalled(true)
          setError(`连续多次读取登录窗口状态失败，请点击「重新同步状态」。${toErrorView(cause).message}`)
        }
      }
    }

    const initialDelay = pollRetryNonce > 0 ? 0 : loginPollIntervalMs
    timerId = window.setTimeout(() => void poll(), initialDelay)
    return () => {
      disposed = true
      controller.abort()
      if (timerId !== null) window.clearTimeout(timerId)
    }
  }, [loginPollIntervalMs, loginWindowRunning, pollRetryNonce, setSession])

  const busy = checking || renewing || startingLogin || loginWindowRunning || credentialsOpen
  const loaded = session !== null
  const expiresAt = canManage ? Date.parse(session?.auth_expires_at ?? '') : NaN

  useEffect(() => {
    if (!loaded) return
    const refresh = async () => {
      if (document.hidden) {
        refreshRequest.current?.abort()
        refreshRequest.current = null
        return
      }
      setNow(Date.now())
      if (busy || actionInProgress.current || refreshRequest.current) return
      const controller = new AbortController()
      refreshRequest.current = controller
      try {
        const next = await getZjwSession(controller.signal)
        if (controller.signal.aborted) return
        setSession(next)
      } catch {
        if (!controller.signal.aborted) setRefreshFailed(true)
      } finally {
        if (refreshRequest.current === controller) refreshRequest.current = null
      }
    }
    const interval = window.setInterval(refresh, SESSION_REFRESH_MS)
    document.addEventListener('visibilitychange', refresh)
    window.addEventListener('focus', refresh)
    window.addEventListener('pageshow', refresh)
    return () => {
      window.clearInterval(interval)
      document.removeEventListener('visibilitychange', refresh)
      window.removeEventListener('focus', refresh)
      window.removeEventListener('pageshow', refresh)
      refreshRequest.current?.abort()
      refreshRequest.current = null
    }
  }, [busy, loaded, setSession])

  useEffect(() => {
    if (!(expiresAt > now)) return
    const delay = Math.min(expiresAt - Date.now(), 2_147_483_647)
    const timer = window.setTimeout(() => setNow(Date.now()), delay)
    return () => window.clearTimeout(timer)
  }, [expiresAt, now])

  const check = async () => {
    if (actionInProgress.current || !canManage || busy) return
    refreshRequest.current?.abort()
    actionInProgress.current = true
    setChecking(true)
    setError(null)
    setNotice(null)
    try {
      setSession(await checkZjwSession())
    } catch (cause) {
      setError(`立即检测失败。${toErrorView(cause).message}`)
    } finally {
      actionInProgress.current = false
      setChecking(false)
    }
  }

  const renew = async () => {
    if (actionInProgress.current || !canManage || busy) return
    refreshRequest.current?.abort()
    actionInProgress.current = true
    setRenewing(true)
    setError(null)
    setNotice(null)
    try {
      setSession(await renewZjwSession())
    } catch (cause) {
      setError(`尝试自动续登失败。${toErrorView(cause).message}`)
    } finally {
      actionInProgress.current = false
      setRenewing(false)
    }
  }

  const openWebLogin = async () => {
    if (actionInProgress.current || !canManage || busy) return
    refreshRequest.current?.abort()
    actionInProgress.current = true
    setStartingLogin(true)
    setPollStalled(false)
    setError(null)
    setNotice(null)
    try {
      setSession(await startZjwLogin())
    } catch (cause) {
      setError(`打开网页登录失败。${toErrorView(cause).message}`)
    } finally {
      actionInProgress.current = false
      setStartingLogin(false)
    }
  }

  const handleSaveCredentials = async (payload: ZjwCredentialsUpsertDto) => {
    setError(null)
    setNotice(null)
    const next = await saveZjwCredentials(payload)
    setSession(next)
    setCredentialsOpen(false)
    setNotice('已安全保存组卷网本机凭据（仅本地 0600 文件受保护保存，不入库、不回显）。')
  }

  const handleClearCredentials = async () => {
    setError(null)
    setNotice(null)
    const next = await clearZjwCredentials()
    setSession(next)
    setCredentialsOpen(false)
    setNotice('已清除本机保存的组卷网账号凭据。')
  }

  const handleCancelWebLogin = async () => {
    setError(null)
    setNotice(null)
    try {
      setSession(await cancelZjwLogin())
    } catch (cause) {
      setError(`关闭网页登录失败。${toErrorView(cause).message}`)
    }
  }

  const retryLoad = () => {
    setError(null)
    setNotice(null)
    setLoadAttempt((attempt) => attempt + 1)
  }

  const resyncLoginStatus = () => {
    setError(null)
    setPollStalled(false)
    setPollRetryNonce((nonce) => nonce + 1)
  }

  const pastEstimate = session?.status === 'valid' && expiresAt <= now
  const badge = session && (pastEstimate ? STATUS.pending : STATUS[session.status])
  const interactiveIssue =
    interactiveLoginStatus === 'cancelled'
    || interactiveLoginStatus === 'timeout'
    || interactiveLoginStatus === 'failed'
      ? session?.interactive_login_reason
        || (interactiveLoginStatus === 'timeout'
          ? '等待组卷网登录超时，登录窗口已自动关闭，请重新尝试。'
          : interactiveLoginStatus === 'cancelled'
            ? '登录窗口已关闭，未完成组卷网登录。'
            : '未能完成组卷网网页登录，请重试。')
      : null

  return (
    <section aria-labelledby="zjw-session-title" className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 id="zjw-session-title" className="text-xl font-semibold text-slate-950">组卷网登录态</h2>
            {badge ? <span role="status" className={`rounded-full px-2.5 py-1 text-xs font-medium ${badge.color}`}>{badge.label}</span> : null}
          </div>
          {pastEstimate ? (
            <p className="mt-1 text-sm text-amber-800">已到预计到期时间，请重新检测登录态。</p>
          ) : session?.reason ? <p className="mt-1 text-sm text-slate-600">{session.reason}</p> : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={!canManage || busy}
            onClick={() => void openWebLogin()}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-900 hover:bg-slate-50 disabled:opacity-50"
          >
            {startingLogin || loginWindowRunning ? '登录窗口已打开…' : '打开网页登录'}
          </button>
          <button
            type="button"
            disabled={!canManage || busy}
            onClick={() => {
              refreshRequest.current?.abort()
              setError(null)
              setNotice(null)
              setCredentialsOpen(true)
            }}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-900 hover:bg-slate-50 disabled:opacity-50"
          >
            {session?.credentials_configured ? '更新本机账密' : '配置本机账密'}
          </button>
          <button
            type="button"
            disabled={!canManage || busy}
            onClick={() => void renew()}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-900 hover:bg-slate-50 disabled:opacity-50"
          >
            {renewing ? '续登中…' : '尝试自动续登'}
          </button>
          <button
            type="button"
            disabled={!canManage || busy}
            onClick={() => void check()}
            className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {checking ? '检测中…' : '立即检测'}
          </button>
        </div>
      </div>

      {loginWindowRunning ? (
        <div role="status" className="rounded-lg border border-sky-200 bg-sky-50 p-3 text-sm text-sky-900">
          {session?.interactive_login_reason
            || '已打开组卷网登录窗口。请在弹出的浏览器窗口中完成扫码、短信或人机验证，登录成功后系统将自动保存并关闭窗口。'}
        </div>
      ) : null}
      {interactiveIssue ? (
        <p
          role="alert"
          className={`rounded-lg p-3 text-sm ${
            interactiveLoginStatus === 'failed'
              ? 'bg-red-50 text-red-700'
              : 'bg-amber-50 text-amber-900'
          }`}
        >
          {interactiveIssue}
        </p>
      ) : null}
      {notice ? <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</p> : null}
      {error ? (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-red-50 p-3 text-sm text-red-700">
          <span>{error}</span>
          {pollStalled && loginWindowRunning ? (
            <button
              type="button"
              onClick={resyncLoginStatus}
              className="rounded border border-red-300 bg-white px-2.5 py-1 text-xs font-medium text-red-700 hover:bg-red-100"
            >
              重新同步状态
            </button>
          ) : null}
        </div>
      ) : null}

      {session ? (
        <div className="space-y-3">
          {refreshFailed ? <p className="text-sm text-amber-800">自动刷新失败，当前显示上次读取的状态。</p> : null}
          {canManage ? (
            <>
              <ZjwSessionMaintenance session={session} now={now} />
              <dl aria-live="polite" className="grid gap-3 rounded-lg bg-slate-50 p-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
                <SessionTime label="上次巡检" value={session.checked_at} />
                <SessionTime label="上次自动续期" value={session.refreshed_at} />
                <SessionTime label="Cookie 更新时间" value={session.cookie_updated_at} />
                <SessionTime label="上次自动续登" value={session.renew_attempted_at} />
              </dl>
              <div className="flex flex-wrap gap-2 text-xs">
                <ReadinessTag label="后台定时巡检" enabled={session.auto_check_enabled} trueText="已开启" falseText="未开启" />
                <ReadinessTag label="失效自动续登" enabled={session.auto_renew_enabled} trueText="已开启" falseText="未开启" />
                <ReadinessTag label="本机账密凭据" enabled={session.credentials_configured} trueText="已配置" falseText="未配置" />
              </div>
            </>
          ) : null}
          <WorkflowGuidance session={session} />
        </div>
      ) : error ? (
        <button type="button" onClick={retryLoad} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-700">重新读取</button>
      ) : (
        <p role="status" className="text-sm text-slate-600">正在读取登录态…</p>
      )}

      <ZjwWebLoginDialog
        open={loginWindowRunning}
        reason={session?.interactive_login_reason}
        onCancel={handleCancelWebLogin}
      />

      <ZjwCredentialsDialog
        open={credentialsOpen}
        credentialsConfigured={Boolean(session?.credentials_configured)}
        onClose={() => setCredentialsOpen(false)}
        onSave={handleSaveCredentials}
        onClear={handleClearCredentials}
      />
    </section>
  )
}

function SessionTime({ label, value }: { label: string; value: string | null }) {
  return (
    <div>
      <dt className="text-slate-600">{label}</dt>
      <dd className="mt-1 font-medium text-slate-900">
        {value ? <time dateTime={value}>{new Date(value).toLocaleString('zh-CN', { hour12: false })}</time> : '—'}
      </dd>
    </div>
  )
}

function ReadinessTag({
  label,
  enabled,
  trueText,
  falseText,
}: {
  label: string
  enabled: boolean
  trueText: string
  falseText: string
}) {
  return (
    <span
      className={`rounded-full px-2.5 py-1 font-medium ${
        enabled ? 'bg-emerald-50 text-emerald-800' : 'bg-slate-100 text-slate-600'
      }`}
    >
      {label}：{enabled ? trueText : falseText}
    </span>
  )
}

function WorkflowGuidance({ session }: { session: ZjwSessionDto }) {
  if (!session.configured) {
    return (
      <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-sm text-slate-700">
        当前服务尚未启用组卷网登录态存储或归属管理员配置，就绪后即可直接在本页面通过「打开网页登录」与「配置本机账密」完成管理。
      </div>
    )
  }
  if (!session.owner_matches) {
    return (
      <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-sm text-slate-700">
        仅本机登录态归属管理员可打开组卷网登录窗口、修改或清除本机账密凭据。
      </div>
    )
  }
  return (
    <div className="space-y-1.5 rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs leading-5 text-slate-600">
      <p>
        <strong className="font-medium text-slate-800">一键网页登录：</strong>
        首次登录或遇到人机验证时，点击「打开网页登录」会在当前网页弹窗中实时显示组卷网登录画面（支持扫码、短信及人工验证）；登录成功后会自动保存登录态并关闭弹窗，无需手动确认。
      </p>
      <p>
        <strong className="font-medium text-slate-800">本机安全托管账密：</strong>
        点击「{session.credentials_configured ? '更新本机账密' : '配置本机账密'}」录入账号后，系统可在登录态临期或失效时自动尝试静默续登；账号与密码仅保存在本机 0600 受保护私有文件中，不入库、不写日志，也不回显明文。
      </p>
    </div>
  )
}
