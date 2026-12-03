// Explicit fixtures for component tests that begin after authentication.
// They use the real context but do not test login, session validity or permissions.
import { createElement, type ReactElement, type ReactNode } from 'react'
import { render, type RenderOptions } from '@testing-library/react'
import { renderToStaticMarkup } from 'react-dom/server'
import { vi } from 'vitest'
import { AuthContext, type AuthContextValue } from '@/lib/auth/AuthProvider'
import type { CurrentUser } from '@/lib/auth/types'

export const testAdministrator: CurrentUser = {
  id: 'test-administrator', name: '测试管理员', role: 'admin', expiresAt: '2100-01-01T00:00:00Z',
}
export const testRegularUser: CurrentUser = {
  id: 'test-user', name: '测试用户', role: 'user', expiresAt: '2100-01-01T00:00:00Z',
}

function makeAuth(user: CurrentUser): AuthContextValue {
  return {
    state: { status: 'authenticated', user },
    loginReady: true, preparationError: null, logoutPending: false,
    prepareLogin: vi.fn(async () => {}),
    login: vi.fn(async () => {}), logout: vi.fn(async () => {}),
    revalidate: vi.fn(async () => {}), checkResourceSession: vi.fn(),
  }
}

/** Render static component markup with an explicit test identity, not a session. */
export function renderStaticWithAuth(ui: ReactElement, user: CurrentUser): string {
  return renderToStaticMarkup(createElement(AuthContext.Provider, { value: makeAuth(user) }, ui))
}

export function renderStaticAsAdministrator(ui: ReactElement): string {
  return renderStaticWithAuth(ui, testAdministrator)
}

/** The calling test must explicitly choose its identity; no app fallback is added. */
export function renderWithAuth(
  ui: ReactElement,
  user: CurrentUser,
  options?: Omit<RenderOptions, 'wrapper'>,
) {
  const auth = makeAuth(user)
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(AuthContext.Provider, { value: auth }, children)
  return { ...render(ui, { ...options, wrapper }), auth }
}

/** Explicit shorthand for existing suites whose subject is the administrator UI. */
export function renderAsAdministrator(ui: ReactElement, options?: Omit<RenderOptions, 'wrapper'>) {
  return renderWithAuth(ui, testAdministrator, options)
}
