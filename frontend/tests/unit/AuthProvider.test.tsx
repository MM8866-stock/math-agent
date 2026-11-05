import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import axios, { type AxiosResponse } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AuthProvider, safeReturnPath, useAuth } from '@/lib/auth/AuthProvider'
import { api } from '@/lib/api/client'
import { sourceMaterialCacheGeneration } from '@/features/reviews/sourceMaterialCache'

const admin = { id: 'user-1', display_name: '管理员', role: 'admin', expires_at: '2030-01-01T00:00:00Z' }
const response = (data: unknown) => ({ data }) as AxiosResponse

function Probe() {
  const { state, logout, revalidate } = useAuth()
  return <>
    <span data-testid="status">{state.status}</span>
    <span data-testid="identity">{state.status === 'authenticated' ? `${state.user.id}:${state.user.role}` : ''}</span>
    <button onClick={() => { void logout().catch(() => {}) }}>退出</button>
    <button onClick={() => { void revalidate() }}>重新验证</button>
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
    vi.spyOn(api, 'get').mockResolvedValue(response(admin))
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('authenticated'))
    const generation = sourceMaterialCacheGeneration()
    act(() => { window.dispatchEvent(new StorageEvent('storage', { key: 'mathagent-auth-event', newValue: 'new-event' })) })
    expect(screen.getByTestId('status')).toHaveTextContent('unauthenticated')
    expect(sourceMaterialCacheGeneration()).toBeGreaterThan(generation)
  })

  it('treats an expired session as unauthenticated', async () => {
    window.history.replaceState(null, '', '/login')
    const error = new axios.AxiosError('expired', 'ERR_BAD_REQUEST', undefined, undefined,
      { ...response({}), status: 401, statusText: 'Unauthorized' })
    vi.spyOn(api, 'get').mockRejectedValue(error)
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('unauthenticated'))
  })
})
