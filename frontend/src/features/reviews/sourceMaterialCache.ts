/** 只缓存已授权对照后的不可变二进制材料；不缓存审核就绪、对象 URL 或对照 JSON。 */
const MAX_BYTES = 48 * 1024 * 1024
const MAX_ENTRIES = 96
const TTL_MS = 3 * 60 * 1000
const entries = new Map<string, { blob: Blob; expires: number }>()
let bytes = 0
let generation = 0
/** 仅随本次同步失效通知传递，不保存请求、对照结果或错误；signal 将原因限定到发起批次。 */
export interface SourceMaterialInvalidation {
  signal: AbortSignal
  expected: { candidateId: string; bundleHash: string; contentHash: string }
  message: string
}
const invalidationListeners = new Set<(failure?: SourceMaterialInvalidation) => void>()

/** 当前视图只订阅失效，不缓存授权、对照或 ready；clear 后立即撤销已发布门禁。 */
export function subscribeSourceMaterialInvalidation(listener: (failure?: SourceMaterialInvalidation) => void): () => void {
  invalidationListeners.add(listener)
  return () => { invalidationListeners.delete(listener) }
}

/** 材料加载批次用它拒绝清理之前发出的迟到结果，不复用旧授权或就绪状态。 */
export function sourceMaterialCacheGeneration(): number {
  return generation
}

export function clearSourceMaterialCache(failure?: SourceMaterialInvalidation): void {
  generation += 1
  entries.clear()
  bytes = 0
  invalidationListeners.forEach((listener) => listener(failure))
}

export async function cachedSourceBlob(
  key: string,
  load: () => Promise<Blob>,
  signal: AbortSignal,
  bypass = false,
): Promise<Blob> {
  signal.throwIfAborted()
  const loadGeneration = generation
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
  // 清理不能被在途请求撤销，也不能让旧请求删除新 generation 已写入的同 key 条目。
  if (loadGeneration !== generation) return blob
  // 同一对象的并发下载可各自取消；仅完成结果入缓存，不共享带 signal 的 Promise。
  const previous = entries.get(key)
  if (previous) { entries.delete(key); bytes -= previous.blob.size }
  if (blob.size <= MAX_BYTES) {
    entries.set(key, { blob, expires: Date.now() + TTL_MS })
    bytes += blob.size
    while (entries.size > MAX_ENTRIES || bytes > MAX_BYTES) {
      const oldest = entries.entries().next()
      if (oldest.done) break
      const [oldestKey, oldestEntry] = oldest.value
      bytes -= oldestEntry.blob.size
      entries.delete(oldestKey)
    }
  }
  return blob
}

// 页面离开不持久化私有材料；没有 localStorage / service worker / 跨登录磁盘缓存。
if (typeof window !== 'undefined') window.addEventListener('pagehide', () => clearSourceMaterialCache())
