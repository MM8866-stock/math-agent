import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import axios, { type AxiosResponse } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AuthProvider, safeReturnPath, useAuth } from '@/lib/auth/AuthProvider'
import LoginPage from '@/app/login/page'
import { api } from '@/lib/api/client'
import { sourceMaterialCacheGeneration } from '@/features/reviews/sourceMaterialCache'

const admin = { id: 'user-1', display_name: '管理员', role: 'admin', expires_at: '2030-01-01T00:00:00Z' }
const response = (data: unknown) => ({ data }) as AxiosResponse

function Probe() {
  const { state, logout, revalidate, login, loginReady, preparationError, logoutPending } = useAuth()
  return <>
    <span data-testid="status">{state.status}</span>
    <span data-testid="identity">{state.status === 'authenticated' ? `${state.user.id}:${state.user.role}` : ''}</span>
    <button onClick={() => { void logout().catch(() => {}) }}>退出</button>
    <button onClick={() => { void revalidate() }}>重新验证</button>
    <button disabled={!loginReady} onClick={() => { void login('test-user', 'test-password').catch(() => {}) }}>登录</button>
    <span data-testid="ready">{String(loginReady)}</span>
    <span data-testid="pending">{String(logoutPending)}</span>
    <span data-testid="preparation-error">{preparationError}</span>
  </>
}

afterEach(() => {
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

describe('safe return paths', () => {
  it.each([null, '', 'https://evil.example/', '//evil.example/', '/\\\\evil.example', '/%2f%2fevil.example', '/%5cevil.example', '/login?next=/imports', '/path\nnext'])('rejects an unsafe return target %s', (path) => {
    expect(safeReturnPath(path)).toBe('/imports')
  })

  it('preserves a normal same-origin path, query and fragment', () => {
    expect(safeReturnPath('/papers?page=2#section')).toBe('/papers?page=2#section')
  })
})

describe('browser authentication state', () => {
  it('fails closed when the authentication provider is absent', () => {
    expect(() => render(<Probe />)).toThrow('AuthProvider 缺失')
  })

  it('uses the server identity and never defaults to an administrator', async () => {
    vi.spyOn(api, 'get').mockResolvedValue(response({ ...admin, role: 'user' }))
    render(<AuthProvider><Probe /></AuthProvider>)
    expect(screen.getByTestId('status')).toHaveTextContent('loading')
    await waitFor(() => expect(screen.getByTestId('identity')).toHaveTextContent('user-1:user'))
  })

  it('shows an error rather than authenticated state when identity service fails', async () => {
    vi.spyOn(api, 'get').mockRejectedValue(new Error('network failure'))
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('error'))
    expect(screen.getByTestId('identity')).toBeEmptyDOMElement()
  })

  it('rejects a delayed identity result after logout and invalidates source material', async () => {
    window.history.replaceState(null, '', '/login')
    let resolveMe!: (value: AxiosResponse) => void
    vi.spyOn(api, 'get').mockImplementation(() => new Promise((resolve) => { resolveMe = resolve }))
    vi.spyOn(api, 'post').mockResolvedValue(response(undefined))
    const generation = sourceMaterialCacheGeneration()
    render(<AuthProvider><Probe /></AuthProvider>)
    fireEvent.click(screen.getByRole('button', { name: '退出' }))
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('unauthenticated'))
    expect(sourceMaterialCacheGeneration()).toBeGreaterThan(generation)
    await act(async () => { resolveMe(response(admin)) })
    expect(screen.getByTestId('status')).toHaveTextContent('unauthenticated')
    expect(screen.getByTestId('identity')).toBeEmptyDOMElement()
  })

  it('invalidates source material if server changes identity role', async () => {
    const get = vi.spyOn(api, 'get')
    get.mockResolvedValueOnce(response(admin)).mockResolvedValueOnce(response({ ...admin, role: 'user' }))
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('identity')).toHaveTextContent('user-1:admin'))
    const generation = sourceMaterialCacheGeneration()
    fireEvent.click(screen.getByRole('button', { name: '重新验证' }))
    await waitFor(() => expect(screen.getByTestId('identity')).toHaveTextContent('user-1:user'))
    expect(sourceMaterialCacheGeneration()).toBeGreaterThan(generation)
  })

  it('invalidates identity and cached material on a cross-tab authentication event', async () => {
    window.history.replaceState(null, '', '/login')
    vi.spyOn(api, 'get').mockImplementation(async (url) => response(url === '/auth/context' ? { generation: '0' } : admin))
    vi.spyOn(api, 'post').mockResolvedValue(response(undefined))
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('authenticated'))
    const generation = sourceMaterialCacheGeneration()
    await act(async () => { window.dispatchEvent(new StorageEvent('storage', { key: 'mathagent-auth-event', newValue: 'new-event' })) })
    expect(screen.getByTestId('status')).toHaveTextContent('unauthenticated')
    expect(sourceMaterialCacheGeneration()).toBeGreaterThan(generation)
  })

  it('treats an expired session as unauthenticated', async () => {
    window.history.replaceState(null, '', '/login')
    const error = new axios.AxiosError('expired', 'ERR_BAD_REQUEST', undefined, undefined,
      { ...response({}), status: 401, statusText: 'Unauthorized' })
    vi.spyOn(api, 'get').mockRejectedValue(error)
    vi.spyOn(api, 'post').mockResolvedValue(response(undefined))
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('unauthenticated'))
  })
})

function httpError(status: number) {
  return new axios.AxiosError('test error', 'ERR_BAD_REQUEST', undefined, undefined,
    { ...response({}), status, statusText: 'Error' })
}

// These tests mock HTTP, not Cookie storage or backend CAS transactions.
describe('family protocol state transitions', () => {
  it('prepares an explicit new login on the login page with an existing session', async () => {
    window.history.replaceState(null, '', '/login')
    const get = vi.spyOn(api, 'get').mockImplementation(async (url) => response(url === '/auth/context' ? { generation: '9' } : admin))
    const post = vi.spyOn(api, 'post').mockResolvedValue(response(undefined))
    render(<AuthProvider><LoginPage /></AuthProvider>)
    await waitFor(() => expect(screen.getByRole('button', { name: '登录' })).toBeEnabled())
    expect(get).toHaveBeenCalledWith('/auth/context')
    expect(post.mock.calls.filter(([url]) => url === '/auth/bootstrap')).toHaveLength(1)
    expect(post.mock.calls.filter(([url]) => url === '/auth/login')).toHaveLength(0)
    await act(async () => { window.dispatchEvent(new Event('focus')) })
    expect(post.mock.calls.filter(([url]) => url === '/auth/bootstrap')).toHaveLength(1)
  })

  function unauthenticatedContext() {
    window.history.replaceState(null, '', '/login')
    const get = vi.spyOn(api, 'get').mockImplementation(async (url) => {
      if (url === '/auth/me') throw httpError(401)
      if (url === '/auth/context') return response({ generation: '7' })
      throw new Error('unexpected GET ' + url)
    })
    const post = vi.spyOn(api, 'post').mockResolvedValue(response(undefined))
    return { get, post }
  }

  it.each(['focus', 'storage'])('reprepares after an already-unauthenticated %s event', async (event) => {
    const { post } = unauthenticatedContext()
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('ready')).toHaveTextContent('true'))
    expect(post.mock.calls.filter(([url]) => url === '/auth/bootstrap')).toHaveLength(1)
    await act(async () => {
      window.dispatchEvent(event === 'focus' ? new Event('focus') :
        new StorageEvent('storage', { key: 'mathagent-auth-event', newValue: 'changed' }))
    })
    await waitFor(() => expect(post.mock.calls.filter(([url]) => url === '/auth/bootstrap')).toHaveLength(2))
    await waitFor(() => expect(screen.getByTestId('ready')).toHaveTextContent('true'))
    expect(screen.getByRole('button', { name: '登录' })).toBeEnabled()
  })

  it('freezes the prepared generation and does not replay credentials on conflict', async () => {
    const { get, post } = unauthenticatedContext()
    post.mockImplementation(async (url) => {
      if (url === '/auth/login') throw httpError(409)
      return response(undefined)
    })
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('ready')).toHaveTextContent('true'))
    get.mockImplementation(async (url) => {
      if (url === '/auth/me') throw httpError(401)
      return response({ generation: '8' })
    })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '登录' })) })
    await waitFor(() => expect(screen.getByTestId('ready')).toHaveTextContent('true'))
    expect(post.mock.calls.filter(([url]) => url === '/auth/login')).toEqual([
      ['/auth/login', { username: 'test-user', password: 'test-password', generation: '7' }],
    ])
    expect(screen.getByTestId('status')).toHaveTextContent('unauthenticated')
  })

  it('keeps the same logout request ID after an unknown result and blocks login', async () => {
    window.history.replaceState(null, '', '/login')
    vi.spyOn(api, 'get').mockImplementation(async (url) => response(url === '/auth/context' ? { generation: '9' } : admin))
    let attempts = 0
    const post = vi.spyOn(api, 'post').mockImplementation(async (url) => {
      if (url === '/auth/logout' && ++attempts === 1) throw new Error('response lost')
      return response(undefined)
    })
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('authenticated'))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '退出' })) })
    expect(screen.getByTestId('pending')).toHaveTextContent('true')
    expect(screen.getByTestId('status')).toHaveTextContent('error')
    expect(screen.getByRole('button', { name: '登录' })).toBeDisabled()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '退出' })) })
    const calls = post.mock.calls.filter(([url]) => url === '/auth/logout')
    expect(calls).toHaveLength(2)
    expect(calls[1][1]).toEqual(calls[0][1])
    expect(calls[0][1]).toEqual({ request_id: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/) })
    await waitFor(() => expect(screen.getByTestId('pending')).toHaveTextContent('false'))
    expect(screen.getByTestId('status')).toHaveTextContent('unauthenticated')
  })

  it('does not allow login when bootstrap succeeded but cookie-bound context fails', async () => {
    const { get, post } = unauthenticatedContext()
    get.mockRejectedValue(httpError(401))
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('preparation-error')).not.toBeEmptyDOMElement())
    expect(screen.getByRole('button', { name: '登录' })).toBeDisabled()
    expect(post.mock.calls.filter(([url]) => url === '/auth/login')).toHaveLength(0)
    expect(post.mock.calls.filter(([url]) => url === '/auth/bootstrap')).toHaveLength(1)
  })
})
