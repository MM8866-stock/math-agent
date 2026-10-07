// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/useRegionAsset.ts）。
/**
 * 模块职责：裁剪校对所需的已认证二进制资源加载，以及相关错误文案归一。
 */

'use client'

import { useEffect, useState } from 'react'
import { isAxiosError } from 'axios'
import { toErrorView } from '@/lib/view-models/errors'

/** 资源加载状态：加载中、就绪或失败。 */
export type RegionAssetStatus = 'loading' | 'ready' | 'error'

/** 把资源加载或保存类异常翻成可操作的中文提示；preserveInput 时追加「输入已保留」。 */
export function regionReviewError(cause: unknown, preserveInput = false): string {
  const view = toErrorView(cause)
  const response = isAxiosError(cause) ? cause.response : undefined
  const suffix = preserveInput ? '输入已保留，未自动刷新或重跑。' : ''
  if (view.forbidden || response?.status === 403) return `当前账号没有执行此操作的权限，请确认登录与任务权限。${suffix}`
  if (view.conflict || response?.status === 409) return `修订或材料已变化，请显式刷新最新详情后再操作。${suffix}`
  const data: unknown = response?.data
  if (typeof data === 'object' && data !== null && 'error' in data) {
    const error = data.error
    if (typeof error === 'object' && error !== null && 'code' in error && 'message' in error
      && error.code === 'VALIDATION_ERROR' && typeof error.message === 'string' && error.message.length <= 300) {
      return `${error.message}。${suffix}`
    }
  }
  if (!response && cause instanceof Error && !isAxiosError(cause)) return cause.message
  return `${view.message}${suffix}`
}

/** 每个可见资源独立持有已认证 blob；切换、重试和卸载都 abort/revoke，不使用模拟图。 */
export function useRegionAsset(key: string, load: (signal: AbortSignal) => Promise<Blob>) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{ key: string; attempt: number; url: string; error: string } | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    let active = true
    let url: string | null = null
    load(controller.signal).then((blob) => {
      if (!active || controller.signal.aborted) return
      if (!blob.size) throw new Error('资源为空，请重试或刷新当前修订。')
      url = URL.createObjectURL(blob)
      setResult({ key, attempt, url, error: '' })
    }).catch((cause: unknown) => {
      if (active && !controller.signal.aborted) setResult({ key, attempt, url: '', error: regionReviewError(cause) })
    })
    return () => {
      active = false
      controller.abort()
      if (url) URL.revokeObjectURL(url)
    }
  }, [key, load, attempt])
  const current = result?.key === key && result.attempt === attempt ? result : null
  return {
    url: current?.url ?? '', error: current?.error ?? '',
    retry: () => setAttempt((previous) => previous + 1),
    fail: (message: string) => setResult((previous) => previous?.key === key && previous.attempt === attempt ? { ...previous, error: message } : previous),
  }
}
