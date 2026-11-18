// Simulated 401 timing regressions for browser session invalidation.
// HTTP is intercepted by MSW; this suite does not prove natural server-side
// expiry, real Cookie deletion, or a real browser navigation. It covers the
// client contract that a 401 invalidates the current identity, navigates once
// to the same-site login return path, ignores a late identity response, and
// removes the authenticated business surface so a stale page cannot submit.

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { getBrowserInstallation } from '@/lib/auth/installation'

vi.mock('@/lib/auth/installation', () => ({ getBrowserInstallation: vi.fn() }))

import { AppShell } from '@/components/AppShell'
import { api } from '@/lib/api/client'
import { AuthProvider, useAuth } from '@/lib/auth/AuthProvider'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const user = { id: 'user-1', display_name: '用户', role: 'user', expires_at: '2100-01-01T00:00:00Z' }
const installation = 'A'.repeat(43)

beforeEach(() => {
  vi.mocked(getBrowserInstallation).mockResolvedValue(installation)
})

afterEach(() => {
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

/**
 * jsdom 29 does not implement navigation, and window.location.replace is a
 * non-configurable own property. Capture the call at the test environment's
 * Location implementation so the assertion observes the exact URL the product
 * asked the browser to navigate to, without a real page unload.
 */
function captureLoginNavigation() {
  const location = window.location
  const implSymbol = Object.getOwnPropertySymbols(location).find((symbol) => symbol.description === 'impl')
  if (!implSymbol) throw new Error('jsdom Location implementation is unavailable')
  const impl = (location as unknown as Record<symbol, { replace: (url: string) => void }>)[implSymbol]
  const original = impl.replace
  const calls: string[] = []
  impl.replace = (url: string) => { calls.push(url) }
  return {
    calls,
    restore() { impl.replace = original },
  }
}

function authPreparation() {
  return [
    http.post(`${BASE}/auth/bootstrap`, () => new HttpResponse(null, { status: 204 })),
    http.get(`${BASE}/auth/context`, () => HttpResponse.json({ generation: '0' })),
  ]
}

function IdentityProbe({ onRevalidated }: { onRevalidated?: () => void } = {}) {
  const { state, revalidate } = useAuth()
  return <>
    <span data-testid="session">{state.status}</span>
    <span data-testid="identity">{state.status === 'authenticated' ? state.user.id : ''}</span>
    <button onClick={() => { void revalidate().finally(onRevalidated) }}>重新验证</button>
  </>
}

function SubmitProbe() {
  const currentUser = useCurrentUser()
  return <>
    <span data-testid="submit-identity">{currentUser.id}</span>
    <button onClick={() => { void api.post('/test-protected').catch(() => {}) }}>提交</button>
  </>
}

describe('browser session invalidation timing', () => {
  it('redirects a business 401 to login with the current same-site path', async () => {
    window.history.replaceState(null, '', '/imports?page=2#task-9')
    const navigation = captureLoginNavigation()
    server.use(
      http.get(`${BASE}/auth/me`, () => HttpResponse.json(user)),
      http.get(`${BASE}/test-protected`, () => new HttpResponse(null, { status: 401 })),
      ...authPreparation(),
    )
    try {
      render(<AuthProvider><IdentityProbe /></AuthProvider>)
      await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent(/^authenticated$/))
      await act(async () => {
        await expect(api.get('/test-protected')).rejects.toMatchObject({ response: { status: 401 } })
      })
      await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent(/^unauthenticated$/))
      expect(navigation.calls).toEqual([
        `/login?returnTo=${encodeURIComponent('/imports?page=2#task-9')}`,
      ])
    } finally {
      navigation.restore()
    }
  })

  it('coalesces concurrent business 401 responses into one login navigation', async () => {
    window.history.replaceState(null, '', '/imports')
    const navigation = captureLoginNavigation()
    let release!: () => void
    const gate = new Promise<void>((resolve) => { release = resolve })
    let held = 0
    server.use(
      http.get(`${BASE}/auth/me`, () => HttpResponse.json(user)),
      http.get(`${BASE}/test-protected-a`, async () => {
        held += 1
        await gate
        return new HttpResponse(null, { status: 401 })
      }),
      http.get(`${BASE}/test-protected-b`, async () => {
        held += 1
        await gate
        return new HttpResponse(null, { status: 401 })
      }),
      ...authPreparation(),
    )
    let settled: Promise<unknown> | undefined
    try {
      render(<AuthProvider><IdentityProbe /></AuthProvider>)
      await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent(/^authenticated$/))
      const concurrent = Promise.allSettled([
        api.get('/test-protected-a'),
        api.get('/test-protected-b'),
      ])
      settled = concurrent
      await waitFor(() => expect(held).toBe(2))
      await act(async () => {
        release()
        await concurrent
      })
      await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent(/^unauthenticated$/))
      expect(navigation.calls).toHaveLength(1)
      expect(navigation.calls[0]).toMatch(/^\/login\?returnTo=%2Fimports$/)
    } finally {
      release()
      if (settled) {
        const pending = settled
        await act(async () => { await pending })
      }
      navigation.restore()
    }
  })

  it('ignores a late identity response from before a business 401', async () => {
    window.history.replaceState(null, '', '/login')
    let meCalls = 0
    let releaseLateMe!: (value: typeof user) => void
    const lateMe = new Promise<typeof user>((resolve) => { releaseLateMe = resolve })
    let revalidated!: () => void
    const revalidatedPromise = new Promise<void>((resolve) => { revalidated = resolve })
    server.use(
      http.get(`${BASE}/auth/me`, async () => {
        meCalls += 1
        if (meCalls === 1) return HttpResponse.json(user)
        return HttpResponse.json(await lateMe)
      }),
      http.get(`${BASE}/test-protected`, () => new HttpResponse(null, { status: 401 })),
      ...authPreparation(),
    )
    let revalidationStarted = false
    let lateMeReleased = false
    try {
      render(<AuthProvider><IdentityProbe onRevalidated={revalidated} /></AuthProvider>)
      await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent(/^authenticated$/))
      expect(screen.getByTestId('identity')).toHaveTextContent('user-1')

      fireEvent.click(screen.getByRole('button', { name: '重新验证' }))
      revalidationStarted = true
      await waitFor(() => expect(meCalls).toBe(2))
      await act(async () => {
        await expect(api.get('/test-protected')).rejects.toMatchObject({ response: { status: 401 } })
      })
      await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent(/^unauthenticated$/))

      await act(async () => {
        lateMeReleased = true
        releaseLateMe(user)
        await revalidatedPromise
      })
      expect(screen.getByTestId('session')).toHaveTextContent(/^unauthenticated$/)
      expect(screen.getByTestId('identity')).toBeEmptyDOMElement()
    } finally {
      if (!lateMeReleased) {
        if (revalidationStarted) {
          await act(async () => {
            releaseLateMe(user)
            await revalidatedPromise
          })
        } else {
          releaseLateMe(user)
        }
      }
    }
  })

  it('removes the authenticated business surface after a 401 so a stale page cannot submit', async () => {
    window.history.replaceState(null, '', '/imports')
    const navigation = captureLoginNavigation()
    server.use(
      http.get(`${BASE}/auth/me`, () => HttpResponse.json(user)),
      http.post(`${BASE}/test-protected`, () => new HttpResponse(null, { status: 401 })),
      ...authPreparation(),
    )
    try {
      render(<AuthProvider><AppShell><SubmitProbe /></AppShell></AuthProvider>)
      await waitFor(() => expect(screen.getByRole('button', { name: '提交' })).toBeVisible())
      expect(screen.getByTestId('submit-identity')).toHaveTextContent('user-1')

      fireEvent.click(screen.getByRole('button', { name: '提交' }))
      await waitFor(() => expect(screen.queryByRole('button', { name: '提交' })).not.toBeInTheDocument())
      expect(screen.getByText('正在跳转至登录页…')).toBeVisible()
      expect(screen.queryByRole('navigation', { name: '控制台主导航' })).not.toBeInTheDocument()
      expect(navigation.calls).toHaveLength(1)
    } finally {
      navigation.restore()
    }
  })
})
