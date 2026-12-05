'use client'

import axios from 'axios'
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { api, setAuthFailureHandler } from '@/lib/api/client'
import { clearSourceMaterialCache } from '@/features/reviews/sourceMaterialCache'
import type { CurrentUser, UserRole } from './types'

type SessionResponse = {
  id: string
  display_name: string
  role: UserRole
  expires_at: string | null
  local_development?: true
}
type AuthState =
  | { status: 'loading' }
  | { status: 'authenticated'; user: CurrentUser }
  | { status: 'unauthenticated' }
  | { status: 'error'; message?: string }

export type AuthContextValue = {
  state: AuthState
  login: (username: string, password: string) => Promise<void>
  logout: () => Promise<void>
  revalidate: () => Promise<void>
  checkResourceSession: () => void
  loginReady: boolean
  preparationError: string | null
  prepareLogin: () => Promise<void>
  logoutPending: boolean
}

export const AuthContext = createContext<AuthContextValue | null>(null)
const channelKey = 'mathagent-auth-event'

function asUser(value: SessionResponse): CurrentUser {
  if (!value || typeof value.id !== 'string' || typeof value.display_name !== 'string' ||
      (value.role !== 'admin' && value.role !== 'user')) {
    throw new Error('无效的身份响应')
  }
  if (value.local_development === true && value.role === 'user' && value.expires_at === null) {
    return { id: value.id, name: value.display_name, role: value.role, localDevelopment: true }
  }
  if (typeof value.expires_at !== 'string') throw new Error('无效的身份响应')
  return { id: value.id, name: value.display_name, role: value.role, expiresAt: value.expires_at }
}

/** 仅返回相对站内路径，拒绝协议相对地址、反斜杠及控制字符。 */
export function safeReturnPath(path: string | null): string {
  if (!path || !path.startsWith('/') || path.startsWith('//') || /[\\\u0000-\u001f\u007f]/.test(path)) return '/imports'
  try {
    const url = new URL(path, window.location.origin)
    if (url.origin !== window.location.origin || url.pathname.startsWith('//') || /%2f|%5c/i.test(url.pathname) || url.pathname === '/login') return '/imports'
    return `${url.pathname}${url.search}${url.hash}`
  } catch {
    return '/imports'
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: 'loading' })
  const [loginReady, setLoginReady] = useState(false)
  const [preparationError, setPreparationError] = useState<string | null>(null)
  const [logoutPending, setLogoutPending] = useState(false)
  const generation = useRef<string | null>(null)
  const pendingLogout = useRef<string | null>(null)
  const preparation = useRef<{ epoch: number; promise: Promise<void> } | null>(null)
  const epoch = useRef(0)
  const navigating = useRef(false)
  const mutation = useRef(false)
  const flight = useRef<{ epoch: number; promise: Promise<void> } | null>(null)
  const resourcePending = useRef<number | null>(null)
  const resourceTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  // 保留上次身份用于比较：验证网络错误不代表账户已退出或身份已改变。
  const identity = useRef<Pick<CurrentUser, 'id' | 'role'> | null>(null)

  const navigateToLogin = useCallback(() => {
    if (typeof window === 'undefined' || window.location.pathname === '/login' || navigating.current) return
    navigating.current = true
    const path = safeReturnPath(window.location.pathname + window.location.search + window.location.hash)
    window.location.replace(`/login?returnTo=${encodeURIComponent(path)}`)
  }, [])

  const invalidate = useCallback(() => {
    ++epoch.current
    generation.current = null
    setLoginReady(false)
    identity.current = null
    clearSourceMaterialCache()
    if (pendingLogout.current) {
      setState({ status: 'error', message: '退出结果尚未确认，请重试退出。' })
      return
    }
    setState({ status: 'unauthenticated' })
    navigateToLogin()
  }, [navigateToLogin])

  const prepareLogin = useCallback((): Promise<void> => {
    if (mutation.current || pendingLogout.current) return Promise.resolve()
    const requestEpoch = epoch.current
    if (preparation.current?.epoch === requestEpoch) return preparation.current.promise
    const promise = (async () => {
      generation.current = null
      setLoginReady(false)
      setPreparationError(null)
      try {
        await api.post('/auth/bootstrap')
        if (requestEpoch !== epoch.current || mutation.current || pendingLogout.current) return
        const response = await api.get<{ generation: string }>('/auth/context')
        if (typeof response.data?.generation !== 'string' || !/^(0|[1-9][0-9]{0,18})$/.test(response.data.generation) || (response.data.generation.length === 19 && response.data.generation > '9223372036854775807')) throw new Error('无效的认证上下文')
        if (requestEpoch !== epoch.current || mutation.current || pendingLogout.current) return
        generation.current = response.data.generation
        setLoginReady(true)
      } catch {
        if (requestEpoch === epoch.current) setPreparationError('无法准备安全登录。请检查浏览器是否允许 IndexedDB 和 Cookie，或重试。')
      }
    })()
    preparation.current = { epoch: requestEpoch, promise }
    void promise.finally(() => { if (preparation.current?.promise === promise) preparation.current = null })
    return promise
  }, [])

  const revalidate = useCallback((): Promise<void> => {
    if (mutation.current || pendingLogout.current) return Promise.resolve()
    const requestEpoch = epoch.current
    if (flight.current?.epoch === requestEpoch) return flight.current.promise
    const promise = (async () => {
      try {
        const response = await api.get<SessionResponse>('/auth/me')
        const user = asUser(response.data)
        if (requestEpoch !== epoch.current) return
        if (identity.current && (identity.current.id !== user.id || identity.current.role !== user.role)) {
          ++epoch.current
          clearSourceMaterialCache()
        }
        identity.current = { id: user.id, role: user.role }
        setState({ status: 'authenticated', user })
      } catch (error) {
        if (requestEpoch !== epoch.current) return
        if (axios.isAxiosError(error) && error.response?.status === 401) invalidate()
        else setState({ status: 'error' })
      }
    })()
    flight.current = { epoch: requestEpoch, promise }
    void promise.finally(() => {
      if (flight.current?.promise === promise) flight.current = null
    })
    return promise
  }, [invalidate])

  // 资源事件最多合并为一项待执行检查；飞行中的 /me 不能代表之后发生的事件。
  const scheduleResourceCheck = useCallback(() => {
    if (resourceTimer.current !== null) return
    resourceTimer.current = setTimeout(function run() {
      resourceTimer.current = null
      const pendingEpoch = resourcePending.current
      if (pendingEpoch === null || pendingEpoch !== epoch.current || mutation.current) {
        resourcePending.current = null
        return
      }
      if (flight.current?.epoch === pendingEpoch) {
        resourceTimer.current = setTimeout(run, 1000)
        return
      }
      resourcePending.current = null
      void revalidate()
    }, 1000)
  }, [revalidate])

  const renderedEpoch = epoch.current
  const checkResourceSession = useCallback(() => {
    if (mutation.current || renderedEpoch !== epoch.current || !identity.current) return
    resourcePending.current = renderedEpoch
    scheduleResourceCheck()
  }, [renderedEpoch, scheduleResourceCheck])

  useEffect(() => {
    // Capture the ref object, not its current value: cleanup must invalidate
    // every request started during the effect's entire lifetime.
    const epochRef = epoch
    setAuthFailureHandler({ currentEpoch: () => epoch.current, onUnauthorized: invalidate })
    void revalidate()
    const onFocus = () => { if (document.visibilityState === 'visible') void revalidate() }
    const onStorage = (event: StorageEvent) => { if (event.key === channelKey && event.newValue) invalidate() }
    window.addEventListener('focus', onFocus)
    document.addEventListener('visibilitychange', onFocus)
    window.addEventListener('storage', onStorage)
    return () => {
      ++epochRef.current
      resourcePending.current = null
      if (resourceTimer.current !== null) clearTimeout(resourceTimer.current)
      resourceTimer.current = null
      setAuthFailureHandler(null)
      window.removeEventListener('focus', onFocus)
      document.removeEventListener('visibilitychange', onFocus)
      window.removeEventListener('storage', onStorage)
    }
  }, [invalidate, revalidate])

  useEffect(() => {
    if (state.status === 'unauthenticated' && !pendingLogout.current) void prepareLogin()
  }, [state, prepareLogin])

  // 可见页面定期确认会话；到期时额外确认。隐藏页面由 focus/visibility 恢复检查。
  const expiresAt = state.status === 'authenticated' ? state.user.expiresAt : null
  useEffect(() => {
    if (state.status !== 'authenticated' && !(state.status === 'error' && identity.current)) return
    const check = () => { if (document.visibilityState === 'visible') void revalidate() }
    const interval = setInterval(check, 30_000)
    const expires = expiresAt ? Date.parse(expiresAt) : NaN
    const remaining = expires - Date.now()
    const expiryTimer = Number.isFinite(remaining) && remaining > 0 && remaining < 2_147_483_647
      ? setTimeout(check, remaining + 100) : null
    return () => {
      clearInterval(interval)
      if (expiryTimer !== null) clearTimeout(expiryTimer)
    }
  }, [state.status, expiresAt, revalidate])

  const login = useCallback(async (username: string, password: string) => {
    if (mutation.current || pendingLogout.current) throw new Error('认证操作正在进行或退出尚未确认')
    const snapshot = generation.current
    if (!snapshot) throw new Error('登录上下文尚未准备好，请重试')
    mutation.current = true
    const requestEpoch = ++epoch.current
    generation.current = null
    setLoginReady(false)
    identity.current = null
    clearSourceMaterialCache()
    setState({ status: 'loading' })
    let succeeded = false
    // 请求结果未知也可能已设置 Cookie；使并发身份结果失效。
    let mayHaveChangedCookie = true
    try {
      const response = await api.post<SessionResponse>('/auth/login', { username, password, generation: snapshot })
      const user = asUser(response.data)
      if (requestEpoch !== epoch.current) throw new Error('登录状态已变化，请重试')
      navigating.current = false
      identity.current = { id: user.id, role: user.role }
      succeeded = true
      setState({ status: 'authenticated', user })
    } catch (error) {
      if (axios.isAxiosError(error) && error.response) mayHaveChangedCookie = false
      if (requestEpoch === epoch.current) setState({ status: 'unauthenticated' })
      throw error
    } finally {
      mutation.current = false
      if (mayHaveChangedCookie) {
        try { localStorage.setItem(channelKey, String(Date.now()) + Math.random()) } catch { /* storage may be unavailable */ }
      }
      if (mayHaveChangedCookie && !succeeded && requestEpoch !== epoch.current && !pendingLogout.current) invalidate()
      if (!succeeded && requestEpoch === epoch.current) void prepareLogin()
    }
  }, [invalidate, prepareLogin])

  const logout = useCallback(async () => {
    if (mutation.current) return
    if (!pendingLogout.current) {
      if (typeof crypto === 'undefined' || typeof crypto.randomUUID !== 'function') {
        setState({ status: 'error', message: '浏览器安全随机数不可用，无法退出。' })
        throw new Error('浏览器安全随机数不可用')
      }
      pendingLogout.current = crypto.randomUUID()
      setLogoutPending(true)
    }
    const requestId = pendingLogout.current
    mutation.current = true
    ++epoch.current
    generation.current = null
    setLoginReady(false)
    identity.current = null
    clearSourceMaterialCache()
    setState({ status: 'loading' })
    try {
      await api.post('/auth/logout', { request_id: requestId })
      pendingLogout.current = null
      setLogoutPending(false)
      try { localStorage.setItem(channelKey, String(Date.now()) + Math.random()) } catch { /* storage may be unavailable */ }
      invalidate()
    } catch (error) {
      setState({ status: 'error', message: '退出结果尚未确认，请重试退出。' })
      throw error
    } finally {
      mutation.current = false
    }
  }, [invalidate])

  const value = useMemo<AuthContextValue>(
    () => ({
      state,
      login,
      logout,
      revalidate,
      checkResourceSession,
      loginReady,
      preparationError,
      prepareLogin,
      logoutPending,
    }),
    [state, login, logout, revalidate, checkResourceSession, loginReady, preparationError, prepareLogin, logoutPending],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const value = useContext(AuthContext)
  if (!value) throw new Error('AuthProvider 缺失')
  return value
}
