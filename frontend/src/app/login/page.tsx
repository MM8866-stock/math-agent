'use client'

import axios from 'axios'
import { useRouter } from 'next/navigation'
import { useEffect, useState, type FormEvent } from 'react'
import { safeReturnPath, useAuth } from '@/lib/auth/AuthProvider'

export default function LoginPage() {
  const router = useRouter()
  const { state, login, loginReady, preparationError, prepareLogin } = useAuth()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (state.status === 'authenticated') void prepareLogin()
  }, [state.status, prepareLogin])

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
      setError(axios.isAxiosError(err) && err.response?.status === 401 ? '用户名或密码错误' : axios.isAxiosError(err) && err.response?.status === 409 ? '登录状态已变化，请重新输入密码后重试。' : '登录失败，请重新输入密码后重试。')
    } finally {
      setPending(false)
    }
  }

  return <main className="flex min-h-screen items-center justify-center bg-slate-50 p-6">
    <form onSubmit={submit} className="w-full max-w-sm space-y-4 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
      <h1 className="text-xl font-semibold">登录 MathAgent</h1>
      <label className="block text-sm">用户名<input autoComplete="username" required value={username} onChange={(e) => setUsername(e.target.value)} className="mt-1 w-full rounded border border-slate-300 px-3 py-2" /></label>
      <label className="block text-sm">密码<input type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} className="mt-1 w-full rounded border border-slate-300 px-3 py-2" /></label>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      {preparationError && <p role="alert" className="text-sm text-red-700">{preparationError} <button type="button" className="underline" onClick={() => void prepareLogin()}>重试准备登录</button></p>}
      <button disabled={pending || !loginReady} className="w-full rounded bg-indigo-600 px-4 py-2 text-white disabled:opacity-50">{pending ? '登录中…' : !loginReady ? '正在准备安全登录…' : '登录'}</button>
    </form>
  </main>
}
