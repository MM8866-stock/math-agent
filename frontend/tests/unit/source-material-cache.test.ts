import { afterEach, describe, expect, it, vi } from 'vitest'
import { cachedSourceBlob, clearSourceMaterialCache } from '@/features/reviews/sourceMaterialCache'

afterEach(() => { clearSourceMaterialCache(); vi.useRealTimers() })
const signal = () => new AbortController().signal

describe('确认材料内存缓存', () => {
  it('相同不可变身份复用Blob，不同身份重新获取；显式重试绕过缓存', async () => {
    const load = vi.fn(async () => new Blob(['image']))
    const first = await cachedSourceBlob('a:hash1', load, signal())
    expect(await cachedSourceBlob('a:hash1', load, signal())).toBe(first)
    await cachedSourceBlob('a:hash2', load, signal())
    await cachedSourceBlob('a:hash1', load, signal(), true)
    expect(load).toHaveBeenCalledTimes(3)
  })
  it('失败与取消不缓存', async () => {
    const load = vi.fn(async () => { throw new Error('network') })
    await expect(cachedSourceBlob('a', load, signal())).rejects.toThrow('network')
    await expect(cachedSourceBlob('a', load, signal())).rejects.toThrow('network')
    expect(load).toHaveBeenCalledTimes(2)
    const controller = new AbortController()
    const delayed = vi.fn(async () => { controller.abort(); return new Blob(['bad']) })
    await expect(cachedSourceBlob('b', delayed, controller.signal)).rejects.toThrow()
    const good = vi.fn(async () => new Blob(['good']))
    await cachedSourceBlob('b', good, signal())
    expect(good).toHaveBeenCalledOnce()
  })
  it('三分钟过期，页面离开清空，不跨登录持久化', async () => {
    vi.useFakeTimers()
    const load = vi.fn(async () => new Blob(['image']))
    await cachedSourceBlob('a', load, signal())
    vi.advanceTimersByTime(180_001)
    await cachedSourceBlob('a', load, signal())
    window.dispatchEvent(new Event('pagehide'))
    await cachedSourceBlob('a', load, signal())
    expect(load).toHaveBeenCalledTimes(3)
  })
  it('条目上限淘汰最久未使用的材料', async () => {
    const load = vi.fn(async () => new Blob(['image']))
    for (let i = 0; i < 97; i++) await cachedSourceBlob(String(i), load, signal())
    await cachedSourceBlob('0', load, signal())
    expect(load).toHaveBeenCalledTimes(98)
  })
})
