import { act, render, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, describe, expect, it } from 'vitest'

import { api } from '@/lib/api/client'
import { AuthProvider, useAuth } from '@/lib/auth/AuthProvider'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const user = { id: 'user-1', display_name: '用户', role: 'user', expires_at: '2100-01-01T00:00:00Z' }

function IdentityProbe() {
  const { state } = useAuth()
  return <span data-testid="session">{state.status}</span>
}

afterEach(() => window.history.replaceState(null, '', '/'))

describe('business API authentication integration', () => {
  it('invalidates the active browser identity on a business 401', async () => {
    window.history.replaceState(null, '', '/login')
    server.use(
      http.get(`${BASE}/auth/me`, () => HttpResponse.json(user)),
      http.get(`${BASE}/test-protected`, () => new HttpResponse(null, { status: 401 })),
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
  })
})
