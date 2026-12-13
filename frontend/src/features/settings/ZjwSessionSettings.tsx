'use client'

import { useEffect, useRef, useState } from 'react'

import { checkZjwSession, getZjwSession, renewZjwSession, type ZjwSessionDto } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'

const CREDENTIALS_COMMAND = 'node scripts/zjw/set-credentials.mjs'

const STATUS: Record<ZjwSessionDto['status'], { label: string; color: string }> = {
  valid: { label: '有效', color: 'bg-emerald-50 text-emerald-800' },
  expired: { label: '已失效', color: 'bg-red-50 text-red-700' },
  restricted: { label: '访问受限', color: 'bg-amber-50 text-amber-800' },
  pending: { label: '待检测', color: 'bg-slate-100 text-slate-700' },
  unconfigured: { label: '未配置', color: 'bg-slate-100 text-slate-700' },
}

export function ZjwSessionSettings() {
  const user = useCurrentUser()
  if (user.role !== 'admin') return null
  return <ZjwSessionCard key={user.id} />
}

function ZjwSessionCard() {
  const [session, setSession] = useState<ZjwSessionDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [checking, setChecking] = useState(false)
  const [renewing, setRenewing] = useState(false)
  const [loadAttempt, setLoadAttempt] = useState(0)
  const actionInProgress = useRef(false)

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
  }, [loadAttempt])

  const check = async () => {
    if (actionInProgress.current || !session?.configured || !session.owner_matches) return
    actionInProgress.current = true
    setChecking(true)
    setError(null)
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
    if (actionInProgress.current || !session?.configured || !session.owner_matches) return
    actionInProgress.current = true
    setRenewing(true)
    setError(null)
    try {
      setSession(await renewZjwSession())
    } catch (cause) {
      setError(`尝试自动续登失败。${toErrorView(cause).message}`)
    } finally {
      actionInProgress.current = false
      setRenewing(false)
    }
  }

  const retryLoad = () => {
    setError(null)
    setLoadAttempt((attempt) => attempt + 1)
  }

  const canCheck = Boolean(session?.configured && session.owner_matches)
  const busy = checking || renewing
  const showLogin = session && (
    !session.configured ||
    (session.owner_matches && (
      !session.cookie_updated_at ||
      session.status === 'expired' ||
      session.status === 'restricted'
    ))
  )
  const badge = session && STATUS[session.status]

  return (
    <section aria-labelledby="zjw-session-title" className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 id="zjw-session-title" className="text-xl font-semibold text-slate-950">组卷网登录态</h2>
            {badge ? <span role="status" className={`rounded-full px-2.5 py-1 text-xs font-medium ${badge.color}`}>{badge.label}</span> : null}
          </div>
          {session?.reason ? <p className="mt-1 text-sm text-slate-600">{session.reason}</p> : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={!canCheck || busy}
            onClick={() => void renew()}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-900 disabled:opacity-50"
          >
            {renewing ? '续登中…' : '尝试自动续登'}
          </button>
          <button
            type="button"
            disabled={!canCheck || busy}
            onClick={() => void check()}
            className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
          >
            {checking ? '检测中…' : '立即检测'}
          </button>
        </div>
      </div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {session ? (
        <div className="space-y-3">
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
        </div>
      ) : error ? (
        <button type="button" onClick={retryLoad} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-700">重新读取</button>
      ) : (
        <p role="status" className="text-sm text-slate-600">正在读取登录态…</p>
      )}
      {showLogin ? <LoginInstructions command={session.login_command} /> : null}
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

function CommandCopyRow({
  label,
  command,
  buttonLabel,
}: {
  label: string
  command: string
  buttonLabel: string
}) {
  const input = useRef<HTMLInputElement>(null)
  const [feedback, setFeedback] = useState('')

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command)
      setFeedback('命令已复制。')
    } catch {
      input.current?.focus()
      input.current?.select()
      setFeedback('请手动复制已选中的命令。')
    }
  }

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap gap-2">
        <input
          ref={input}
          aria-label={label}
          readOnly
          value={command}
          onFocus={(event) => event.currentTarget.select()}
          className="min-w-0 flex-1 basis-56 rounded-md border border-slate-200 bg-slate-50 px-3 py-1.5 font-mono text-xs text-slate-900"
        />
        <button type="button" onClick={() => void copy()} className="rounded-md border border-slate-300 px-3 py-1.5 font-medium">{buttonLabel}</button>
      </div>
      {feedback ? <p role="status">{feedback}</p> : null}
    </div>
  )
}

function LoginInstructions({ command }: { command: string }) {
  return (
    <div className="space-y-3 rounded-lg border border-slate-200 p-3 text-sm text-slate-700">
      <div className="space-y-2">
        <p>在本机仓库根目录运行手动登录命令（首次预热浏览器档案或人工通过验证时使用）。完成登录后，回到终端输入 <code>y</code> 保存。</p>
        <CommandCopyRow label="本机登录命令" command={command} buttonLabel="复制登录命令" />
      </div>
      <div className="space-y-2 border-t border-slate-100 pt-2">
        <p>如需启用半自动账密续登，请在交互式终端运行凭据配置命令保存 0600 本机凭据：</p>
        <CommandCopyRow label="本机凭据配置命令" command={CREDENTIALS_COMMAND} buttonLabel="复制凭据命令" />
      </div>
      <p>
        首次启用时，在 <code>backend/.env</code> 中将 <code className="break-all">ZJW_COOKIE_FILE</code> 设为脚本输出文件，
        将 <code className="break-all">ZJW_COOKIE_OWNER_ID</code> 设为归属管理员的用户 ID；若启用定时巡检与半自动续登，同步配置
        <code className="break-all">ZJW_COOKIE_AUTO_CHECK_ENABLED</code>、<code className="break-all">ZJW_COOKIE_AUTO_RENEW_ENABLED</code>
        与 <code className="break-all">ZJW_CREDENTIALS_FILE</code>。配置生效后返回设置页点击「立即检测」或「尝试自动续登」。
      </p>
    </div>
  )
}
