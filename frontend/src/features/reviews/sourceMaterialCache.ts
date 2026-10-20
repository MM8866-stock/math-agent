/** 只缓存已授权对照后的不可变二进制材料；不缓存审核就绪、对象 URL 或对照 JSON。 */
const MAX_BYTES = 48 * 1024 * 1024
const MAX_ENTRIES = 96
const TTL_MS = 3 * 60 * 1000
const entries = new Map<string, { blob: Blob; expires: number }>()
let bytes = 0

export function clearSourceMaterialCache(): void {
  entries.clear()
  bytes = 0
}

export async function cachedSourceBlob(
  key: string,
  load: () => Promise<Blob>,
  signal: AbortSignal,
  bypass = false,
): Promise<Blob> {
  signal.throwIfAborted()
  const cached = entries.get(key)
  if (cached) {
    entries.delete(key)
    bytes -= cached.blob.size
    if (!bypass && cached.expires > Date.now()) {
      entries.set(key, cached)
      bytes += cached.blob.size
      return cached.blob
    }
  }
  const blob = await load()
  signal.throwIfAborted()
  // 同一对象的并发下载可各自取消；仅完成结果入缓存，不共享带 signal 的 Promise。
  const previous = entries.get(key)
  if (previous) { entries.delete(key); bytes -= previous.blob.size }
  if (blob.size <= MAX_BYTES) {
    entries.set(key, { blob, expires: Date.now() + TTL_MS })
    bytes += blob.size
    while (entries.size > MAX_ENTRIES || bytes > MAX_BYTES) {
      const oldest = entries.keys().next().value
      if (oldest === undefined) break
      bytes -= entries.get(oldest)!.blob.size
      entries.delete(oldest)
    }
  }
  return blob
}

// 页面离开不持久化私有材料；没有 localStorage / service worker / 跨登录磁盘缓存。
if (typeof window !== 'undefined') window.addEventListener('pagehide', clearSourceMaterialCache)
