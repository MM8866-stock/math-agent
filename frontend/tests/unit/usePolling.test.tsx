import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { usePolling } from '@/lib/hooks/usePolling'


describe('usePolling', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('invokes tick on the configured interval while enabled', async () => {
    const tick = vi.fn(async () => true)
    renderHook(({ enabled }) => usePolling(enabled, tick, { intervalMs: 1000 }), {
      initialProps: { enabled: true },
    })

    expect(tick).not.toHaveBeenCalled()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(tick).toHaveBeenCalledTimes(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(tick).toHaveBeenCalledTimes(2)
  })

  it('stops scheduling when disabled', async () => {
    const tick = vi.fn(async () => true)
    const { rerender } = renderHook(
      ({ enabled }) => usePolling(enabled, tick, { intervalMs: 500 }),
      { initialProps: { enabled: true } },
    )
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    expect(tick).toHaveBeenCalledTimes(1)

    rerender({ enabled: false })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(tick).toHaveBeenCalledTimes(1)
  })

  it('backs off after failures and recovers after success', async () => {
    let calls = 0
    const tick = vi.fn(async () => {
      calls += 1
      // 前两次失败，之后成功。
      return calls > 2
    })

    renderHook(() => usePolling(true, tick, { intervalMs: 1000 }))

    // t=1000: 第 1 次（失败）→ 下次 2000ms
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(tick).toHaveBeenCalledTimes(1)

    // t=1000+1999: 尚未到期
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1999)
    })
    expect(tick).toHaveBeenCalledTimes(1)

    // t=1000+2000: 第 2 次（失败）→ 下次 4000ms
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
    expect(tick).toHaveBeenCalledTimes(2)

    // t=+3999: 尚未到期
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3999)
    })
    expect(tick).toHaveBeenCalledTimes(2)

    // t=+4000: 第 3 次（成功）→ 恢复 1000ms
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
    expect(tick).toHaveBeenCalledTimes(3)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(tick).toHaveBeenCalledTimes(4)
  })

  it('skips ticks while the document is hidden', async () => {
    let visibility: DocumentVisibilityState = 'visible'
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => visibility,
    })
    const tick = vi.fn(async () => true)
    renderHook(() => usePolling(true, tick, { intervalMs: 1000 }))

    visibility = 'hidden'
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(tick).not.toHaveBeenCalled()

    visibility = 'visible'
    document.dispatchEvent(new Event('visibilitychange'))
    await act(async () => {
      await Promise.resolve()
    })
    expect(tick).toHaveBeenCalledTimes(1)
  })

  it('starts monitoring immediately and bounds error backoff at sixty seconds', async () => {
    let calls = 0
    const tick = vi.fn(async () => ++calls >= 4)
    renderHook(() => usePolling(true, tick, { intervalMs: 15_000, maxBackoffMs: 60_000, immediate: true }))
    await act(async () => { await Promise.resolve() })
    expect(tick).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(29_999) })
    expect(tick).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(tick).toHaveBeenCalledTimes(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(59_999) })
    expect(tick).toHaveBeenCalledTimes(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(tick).toHaveBeenCalledTimes(3)
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(tick).toHaveBeenCalledTimes(4)
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
    expect(tick).toHaveBeenCalledTimes(5)
  })

  it('does not start an immediate request while hidden and cancels timers on unmount', async () => {
    let visibility: DocumentVisibilityState = 'hidden'
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility })
    const tick = vi.fn(async () => true)
    const { unmount } = renderHook(() => usePolling(true, tick, { intervalMs: 15_000, immediate: true }))
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(tick).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
    visibility = 'visible'
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(tick).toHaveBeenCalledTimes(1)
    unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(120_000) })
    expect(tick).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(0)
  })
})
