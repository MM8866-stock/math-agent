'use client'

import { useEffect, useId, useRef, useState, type FormEvent } from 'react'

import type { ZjwCredentialsUpsertDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

const CONTROL_CHARS = /[\x00-\x1f\x7f]/
const MAX_CREDENTIALS_BYTES = 4096

interface ZjwCredentialsDialogProps {
  open: boolean
  credentialsConfigured: boolean
  onClose: () => void
  onSave: (payload: ZjwCredentialsUpsertDto) => Promise<void>
  onClear: () => Promise<void>
}

export function ZjwCredentialsDialog({
  open,
  credentialsConfigured,
  onClose,
  onSave,
  onClear,
}: ZjwCredentialsDialogProps) {
  if (!open) return null
  return (
    <ZjwCredentialsModalContent
      credentialsConfigured={credentialsConfigured}
      onClose={onClose}
      onSave={onSave}
      onClear={onClear}
    />
  )
}

function ZjwCredentialsModalContent({
  credentialsConfigured,
  onClose,
  onSave,
  onClear,
}: Omit<ZjwCredentialsDialogProps, 'open'>) {
  const titleId = useId()
  const descId = useId()
  const usernameId = useId()
  const passwordId = useId()
  const dialogRef = useRef<HTMLElement>(null)
  const usernameInputRef = useRef<HTMLInputElement>(null)

  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [confirmingClear, setConfirmingClear] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const resetAndClose = () => {
    setUsername('')
    setPassword('')
    setError(null)
    setConfirmingClear(false)
    onClose()
  }

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    usernameInputRef.current?.focus()
    return () => {
      if (previous && previous.isConnected) previous.focus()
    }
  }, [])

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        if (!submitting) {
          setUsername('')
          setPassword('')
          setError(null)
          setConfirmingClear(false)
          onClose()
        }
        return
      }
      if (event.key === 'Tab' && dialogRef.current) {
        const focusable = Array.from(
          dialogRef.current.querySelectorAll<HTMLElement>(
            'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
          ),
        )
        if (!focusable.length) return
        const first = focusable[0]
        const last = focusable[focusable.length - 1]
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault()
          last.focus()
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault()
          first.focus()
        }
      }
    }
    window.addEventListener('keydown', handleKeyDown, true)
    return () => window.removeEventListener('keydown', handleKeyDown, true)
  }, [onClose, submitting])

  const validateCredentials = (rawUser: string, rawPassword: string): string | null => {
    if (CONTROL_CHARS.test(rawUser) || CONTROL_CHARS.test(rawPassword)) {
      return '账号或密码不能包含换行或控制字符。'
    }
    const trimmedUser = rawUser.trim()
    if (!trimmedUser) {
      return '请输入组卷网账号。'
    }
    if (!rawPassword.trim()) {
      return '请输入组卷网密码。'
    }
    const serialized = `${JSON.stringify({ username: trimmedUser, password: rawPassword })}\n`
    if (new TextEncoder().encode(serialized).length > MAX_CREDENTIALS_BYTES) {
      return '账号或密码长度超出安全限制，请缩短后重试。'
    }
    return null
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (submitting) return
    const validationError = validateCredentials(username, password)
    if (validationError) {
      setError(validationError)
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      await onSave({ username: username.trim(), password })
      setUsername('')
      setPassword('')
      setConfirmingClear(false)
    } catch (cause) {
      setError(`保存凭据失败。${toErrorView(cause).message}`)
    } finally {
      setSubmitting(false)
    }
  }

  const handleConfirmClear = async () => {
    if (submitting) return
    setSubmitting(true)
    setError(null)
    try {
      await onClear()
      setUsername('')
      setPassword('')
      setConfirmingClear(false)
    } catch (cause) {
      setError(`清除凭据失败。${toErrorView(cause).message}`)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4">
      <section
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descId}
        className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl"
      >
        <div className="flex items-start justify-between gap-3">
          <h2 id={titleId} className="text-lg font-semibold text-slate-950">
            {credentialsConfigured ? '更新组卷网本机账密' : '配置组卷网本机账密'}
          </h2>
          <button
            type="button"
            disabled={submitting}
            onClick={resetAndClose}
            aria-label="关闭账密配置窗口"
            className="rounded-md px-2 py-1 text-sm text-slate-500 hover:bg-slate-100 hover:text-slate-700 disabled:opacity-50"
          >
            关闭
          </button>
        </div>
        <p id={descId} className="mt-2 text-sm leading-6 text-slate-600">
          账号与密码仅保存在本机受保护的 0600 私有文件中，供自动续登使用；不写入数据库、不记录日志，提交或关闭后立即从页面清除且不回显明文。
        </p>
        {credentialsConfigured ? (
          <p className="mt-2 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700">
            当前本机已保存账密凭据（不回显旧账号与旧密码）。填写新信息保存即可覆盖更新，或清除已存凭据。
          </p>
        ) : null}
        {error ? <p role="alert" className="mt-3 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
        <form onSubmit={(event) => void handleSubmit(event)} className="mt-4 space-y-4">
          <label htmlFor={usernameId} className="grid gap-1.5 text-sm font-medium text-slate-700">
            组卷网账号
            <input
              ref={usernameInputRef}
              id={usernameId}
              name="zjw_username"
              type="text"
              autoComplete="off"
              disabled={submitting}
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              placeholder="手机号 / 用户名 / 邮箱"
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-normal text-slate-900 focus:border-slate-950 focus:outline-none"
            />
          </label>
          <label htmlFor={passwordId} className="grid gap-1.5 text-sm font-medium text-slate-700">
            组卷网密码
            <input
              id={passwordId}
              name="zjw_password"
              type="password"
              autoComplete="new-password"
              disabled={submitting}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder="请输入组卷网密码"
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-normal text-slate-900 focus:border-slate-950 focus:outline-none"
            />
          </label>
          {confirmingClear ? (
            <div className="space-y-2 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800">
              <p>确认清除本机已保存的组卷网账号与密码？清除后自动续登将无法使用账密，但不影响当前有效的网页登录态。</p>
              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => setConfirmingClear(false)}
                  className="rounded-md border border-slate-300 bg-white px-3 py-1.5 font-medium text-slate-700 disabled:opacity-50"
                >
                  暂不清除
                </button>
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => void handleConfirmClear()}
                  className="rounded-md bg-red-600 px-3 py-1.5 font-medium text-white hover:bg-red-700 disabled:opacity-50"
                >
                  {submitting ? '清除中…' : '确认清除'}
                </button>
              </div>
            </div>
          ) : null}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
            <div>
              {credentialsConfigured && !confirmingClear ? (
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => {
                    setError(null)
                    setConfirmingClear(true)
                  }}
                  className="rounded-lg border border-red-300 px-3 py-2 text-sm font-medium text-red-700 hover:bg-red-50 disabled:opacity-50"
                >
                  清除已存凭据
                </button>
              ) : null}
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={submitting}
                onClick={resetAndClose}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {submitting ? '保存中…' : '保存凭据'}
              </button>
            </div>
          </div>
        </form>
      </section>
    </div>
  )
}
