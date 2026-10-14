// 模块职责：前端自动化测试（frontend/tests/setup.ts）。

import '@testing-library/jest-dom'
import { server } from './msw/server'
import { beforeAll, afterEach, afterAll, vi } from 'vitest'

vi.mock('next/navigation', async () => {
  const { useSyncExternalStore } = await import('react')
  const navigate = (url: string) => {
    window.history.replaceState(null, '', url)
    window.dispatchEvent(new PopStateEvent('popstate'))
  }
  const router = { replace: vi.fn(navigate), push: vi.fn(navigate) }
  return {
    useRouter: () => router,
    usePathname: () => useSyncExternalStore(
      (notify) => { window.addEventListener('popstate', notify); return () => window.removeEventListener('popstate', notify) },
      () => window.location.pathname,
    ),
    useSearchParams: () => {
      const search = useSyncExternalStore(
        (notify) => { window.addEventListener('popstate', notify); return () => window.removeEventListener('popstate', notify) },
        () => window.location.search,
      )
      return new URLSearchParams(search)
    },
  }
})

// Node 24+ may expose a broken experimental global localStorage unless
// --localstorage-file is set. Prefer a stable in-memory implementation.
const memoryStorage = (() => {
  const store = new Map<string, string>()
  return {
    get length() {
      return store.size
    },
    clear() {
      store.clear()
    },
    getItem(key: string) {
      return store.has(key) ? store.get(key)! : null
    },
    key(index: number) {
      return Array.from(store.keys())[index] ?? null
    },
    removeItem(key: string) {
      store.delete(key)
    },
    setItem(key: string, value: string) {
      store.set(String(key), String(value))
    },
  }
})()

Object.defineProperty(globalThis, 'localStorage', {
  configurable: true,
  value: memoryStorage,
})
if (typeof window !== 'undefined') {
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: memoryStorage,
  })
}

// jsdom 29 尚未实现 HTMLDialogElement 的 showModal/close；产品用原生 <dialog> 抽屉，
// 这里补最小实现让「添加配置」等抽屉可被测试打开，不改变真实浏览器行为。
if (typeof window !== 'undefined' && typeof window.HTMLDialogElement !== 'undefined') {
  const proto = window.HTMLDialogElement.prototype as unknown as Record<string, unknown>
  if (typeof proto.showModal !== 'function') {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
  }
  if (typeof proto.close !== 'function') {
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
    }
  }
}

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }))
afterEach(() => {
  server.resetHandlers()
  localStorage.clear()
  window.history.replaceState(null, '', '/')
})
afterAll(() => server.close())
