import { afterEach, describe, expect, it, vi } from 'vitest'
import { getBrowserInstallation } from '@/lib/auth/installation'

// Minimal event driver, not a browser IndexedDB implementation. This verifies
// ordering/failure handling only; cross-tab transaction serialization needs E2E.
function storage(existing: unknown) {
  const request = { result: existing, onsuccess: () => {} }
  const store = { get: vi.fn(() => request), put: vi.fn() }
  const transaction = {
    objectStore: vi.fn(() => store), oncomplete: () => {}, onabort: () => {}, onerror: () => {},
    abort: vi.fn(() => transaction.onabort()),
  }
  const db = { transaction: vi.fn(() => transaction), close: vi.fn(), createObjectStore: vi.fn(), onversionchange: () => {} }
  const open = { result: db, onsuccess: () => {}, onerror: () => {}, onblocked: () => {}, onupgradeneeded: () => {} }
  const factory = { open: vi.fn(() => open) }
  vi.stubGlobal('indexedDB', factory)
  return { request, store, transaction, db, open, factory }
}

afterEach(() => vi.unstubAllGlobals())

describe('browser installation storage contract', () => {
  it('creates in a readwrite transaction and returns only after commit', async () => {
    const fake = storage(undefined)
    let completed = false
    const promise = getBrowserInstallation().then((value) => { completed = true; return value })
    fake.open.onupgradeneeded()
    fake.open.onsuccess()
    fake.request.onsuccess()
    await Promise.resolve()
    expect(completed).toBe(false)
    expect(fake.db.transaction).toHaveBeenCalledWith('installation', 'readwrite')
    expect(fake.store.get).toHaveBeenCalledWith('id')
    const value = fake.store.put.mock.calls[0][0] as string
    expect(value).toMatch(/^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/)
    expect(atob(value.replace(/-/g, '+').replace(/_/g, '/') + '=')).toHaveLength(32)
    fake.transaction.oncomplete()
    expect(await promise).toBe(value)
    expect(fake.db.close).toHaveBeenCalledOnce()
  })

  it('uses an existing canonical value without replacement', async () => {
    const value = 'A'.repeat(43)
    const fake = storage(value)
    const promise = getBrowserInstallation()
    fake.open.onsuccess()
    fake.request.onsuccess()
    fake.transaction.oncomplete()
    expect(await promise).toBe(value)
    expect(fake.store.put).not.toHaveBeenCalled()
  })

  it.each(['bad', 'A'.repeat(42) + 'B', 42, null])('rejects corrupt stored value %s without regenerating it', async (value) => {
    const fake = storage(value)
    const promise = getBrowserInstallation()
    const rejection = expect(promise).rejects.toThrow('浏览器安全存储')
    fake.open.onsuccess()
    fake.request.onsuccess()
    await rejection
    expect(fake.transaction.abort).toHaveBeenCalledOnce()
    expect(fake.store.put).not.toHaveBeenCalled()
  })

  it('does not return an uncommitted ID when the write aborts', async () => {
    const fake = storage(undefined)
    const promise = getBrowserInstallation()
    const rejection = expect(promise).rejects.toThrow('浏览器安全存储')
    fake.open.onsuccess()
    fake.request.onsuccess()
    fake.transaction.onabort()
    await rejection
    expect(fake.db.close).toHaveBeenCalledOnce()
  })

  it('fails closed if IndexedDB is unavailable or opening throws', async () => {
    vi.stubGlobal('indexedDB', undefined)
    await expect(getBrowserInstallation()).rejects.toThrow('浏览器安全存储不可用')
    vi.stubGlobal('indexedDB', { open: () => { throw new Error('disabled') } })
    await expect(getBrowserInstallation()).rejects.toThrow('浏览器安全存储不可用')
  })
})
