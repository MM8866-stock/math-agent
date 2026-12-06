'use client'

import { isAxiosError } from 'axios'
import { Eye, EyeOff, Layers } from 'lucide-react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useEffect, useState, type FormEvent } from 'react'
import { safeReturnPath, useAuth } from '@/lib/auth/AuthProvider'

export default function LoginPage() {
  const router = useRouter()
  const { state, login, loginReady, preparationError, prepareLogin } = useAuth()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const localDevelopment = state.status === 'authenticated' && state.user.localDevelopment

  useEffect(() => {
    if (localDevelopment) {
      const query = new URLSearchParams(window.location.search)
      router.replace(safeReturnPath(query.get('returnTo')))
    } else if (state.status === 'authenticated') void prepareLogin()
  }, [localDevelopment, state.status, prepareLogin, router])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending) return
    setPending(true)
    setError('')
    try {
      await login(username, password)
      setPassword('')
      router.replace(safeReturnPath(new URLSearchParams(window.location.search).get('returnTo')))
    } catch (err) {
      setPassword('')
      const status = isAxiosError(err) ? err.response?.status : undefined
      setError(status === 401 ? '用户名或密码错误' : status === 409 ? '登录状态已变化，请重新输入密码后重试。' : '登录失败，请重新输入密码后重试。')
    } finally {
      setPending(false)
    }
  }

  if (localDevelopment) return null

  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 p-6">
      <form onSubmit={submit} className="w-full max-w-sm space-y-5 rounded-2xl border border-slate-200 bg-white p-7 shadow-sm">
        <div className="flex items-center gap-3">
          <div className="flex size-10 items-center justify-center rounded-xl bg-gradient-to-tr from-indigo-600 via-blue-600 to-sky-400 text-white shadow-sm">
            <Layers aria-hidden="true" className="size-5" />
          </div>
          <div>
            <h1 className="text-xl font-semibold text-slate-950">登录 MathAgent</h1>
            <p className="text-xs text-slate-500">题目导入、审核与组卷控制台</p>
          </div>
        </div>
        {state.status === 'authenticated' ? (
          <div className="flex items-center justify-between gap-2 rounded-lg bg-indigo-50/70 px-3 py-2 text-xs text-indigo-900">
            <span>当前已登录为 {state.user.name}</span>
            <Link href="/imports" className="font-medium underline">进入控制台</Link>
          </div>
        ) : null}
        <label className="block text-sm font-medium text-slate-700">
          用户名
          <input
            autoComplete="username"
            required
            disabled={pending}
            placeholder="请输入用户名"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            className="mt-1.5 w-full rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-900 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100 disabled:bg-slate-50"
          />
        </label>
        <label className="block text-sm font-medium text-slate-700">
          密码
          <div className="relative mt-1.5">
            <input
              type={showPassword ? 'text' : 'password'}
              autoComplete="current-password"
              required
              disabled={pending}
              placeholder="请输入密码"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 pr-10 font-normal text-slate-900 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100 disabled:bg-slate-50"
            />
            <button
              type="button"
              aria-label={showPassword ? '隐藏密码' : '显示密码'}
              onClick={() => setShowPassword((value) => !value)}
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-slate-400 hover:text-slate-600"
            >
              {showPassword ? <EyeOff aria-hidden="true" className="size-4" /> : <Eye aria-hidden="true" className="size-4" />}
            </button>
          </div>
        </label>
        {error ? <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</p> : null}
        {preparationError ? (
          <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
            {preparationError}{' '}
            <button type="button" className="font-medium underline" onClick={() => void prepareLogin()}>重试准备登录</button>
          </p>
        ) : null}
        <button
          type="submit"
          disabled={pending || !loginReady}
          className="w-full rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-medium text-white shadow-xs transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {pending ? '登录中…' : !loginReady ? '正在准备安全登录…' : '登录'}
        </button>
      </form>
    </main>
  )
}
