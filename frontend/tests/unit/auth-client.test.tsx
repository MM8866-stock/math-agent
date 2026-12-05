import { act, render, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { getBrowserInstallation } from '@/lib/auth/installation'

// HTTP interception only: IndexedDB atomicity is a separate browser test contract.
vi.mock('@/lib/auth/installation', () => ({ getBrowserInstallation: vi.fn() }))

import { api } from '@/lib/api/client'
import { AuthProvider, useAuth } from '@/lib/auth/AuthProvider'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const user = { id: 'user-1', display_name: '用户', role: 'user', expires_at: '2100-01-01T00:00:00Z' }

function IdentityProbe() {
  const { state } = useAuth()
  return <span data-testid="session">
    {state.status}
    {state.status === 'authenticated' && state.user.localDevelopment ? ' 本机开发免登录' : ''}
  </span>
}

const installation = 'A'.repeat(43)
beforeEach(() => vi.mocked(getBrowserInstallation).mockResolvedValue(installation))
afterEach(() => window.history.replaceState(null, '', '/'))

describe('business API authentication integration', () => {
  it('accepts the standard local development identity without a browser session expiry', async () => {
    server.use(http.get(`${BASE}/auth/me`, () =>
      HttpResponse.json({ ...user, expires_at: null, local_development: true })))

    render(<AuthProvider><IdentityProbe /></AuthProvider>)

    await waitFor(() =>
      expect(screen.getByTestId('session')).toHaveTextContent('authenticated 本机开发免登录'))
  })

  it('probes for local development access when browser installation storage is unavailable', async () => {
    vi.mocked(getBrowserInstallation).mockRejectedValueOnce(new Error('storage unavailable'))
    let received: Headers | undefined
    server.use(http.get(`${BASE}/auth/me`, ({ request }) => {
      received = request.headers
      return HttpResponse.json({ ...user, expires_at: null, local_development: true })
    }))

    render(<AuthProvider><IdentityProbe /></AuthProvider>)

    await waitFor(() =>
      expect(screen.getByTestId('session')).toHaveTextContent('authenticated 本机开发免登录'))
    expect(received?.get('X-Browser-Installation')).toBeNull()
  })

  it('invalidates the active browser identity on a business 401', async () => {
    window.history.replaceState(null, '', '/login')
    server.use(
      http.get(`${BASE}/auth/me`, () => HttpResponse.json(user)),
      http.get(`${BASE}/test-protected`, () => new HttpResponse(null, { status: 401 })),
      http.post(`${BASE}/auth/bootstrap`, () => new HttpResponse(null, { status: 204 })),
      http.get(`${BASE}/auth/context`, () => HttpResponse.json({ generation: '0' })),
    )
    render(<AuthProvider><IdentityProbe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent('authenticated'))
    await act(async () => {
      await expect(api.get('/test-protected')).rejects.toMatchObject({ response: { status: 401 } })
    })
    await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent('unauthenticated'))
  })

  it('keeps a valid identity on business 403', async () => {
    server.use(
      http.get(`${BASE}/auth/me`, () => HttpResponse.json(user)),
      http.get(`${BASE}/test-protected`, () => new HttpResponse(null, { status: 403 })),
    )
    render(<AuthProvider><IdentityProbe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent('authenticated'))
    await expect(api.get('/test-protected')).rejects.toMatchObject({ response: { status: 403 } })
    expect(screen.getByTestId('session')).toHaveTextContent('authenticated')
  })

  it('adds the CSRF header on mutations and strips bearer credentials from login', async () => {
    let received: Headers | undefined
    server.use(http.post(`${BASE}/auth/login`, ({ request }) => {
      received = request.headers
      return HttpResponse.json(user)
    }))
    await api.post('/auth/login', {}, { headers: { Authorization: 'Bearer should-not-leak' } })
    expect(received?.get('X-CSRF-Request')).toBe('1')
    expect(received?.get('Authorization')).toBeNull()
    expect(received?.get('X-Browser-Installation')).toBe(installation)
  })

  it('does not leak the installation identifier to business requests', async () => {
    let received: Headers | undefined
    server.use(http.post(`${BASE}/test-protected`, ({ request }) => {
      received = request.headers
      return HttpResponse.json({ ok: true })
    }))
    await api.post('/test-protected', {}, { headers: { 'X-Browser-Installation': installation } })
    expect(received?.get('X-Browser-Installation')).toBeNull()
    expect(received?.get('X-CSRF-Request')).toBe('1')
  })

  it('fails before sending auth HTTP if secure storage is unavailable', async () => {
    const sent = vi.fn()
    server.use(http.post(`${BASE}/auth/login`, () => { sent(); return HttpResponse.json(user) }))
    vi.mocked(getBrowserInstallation).mockRejectedValueOnce(new Error('storage unavailable'))
    await expect(api.post('/auth/login', {})).rejects.toThrow('storage unavailable')
    expect(sent).not.toHaveBeenCalled()
  })
})
