// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/hooks/usePolling.ts）。
/**
 * 模块职责：可见性感知的轮询 Hook，支持失败退避、防重入与卸载清理。
 */

'use client'

import { useEffect, useRef } from 'react'

const DEFAULT_INTERVAL_MS = 2000
const MAX_BACKOFF_MS = 30_000

/** 轮询选项：间隔、页面隐藏时是否暂停、失败时是否指数退避。 */
interface UsePollingOptions {
  /** 正常轮询间隔，默认 2000ms。 */
  intervalMs?: number
  /** 页面不可见时暂停，默认 true。 */
  pauseWhenHidden?: boolean
  /** 网络离线时暂停，默认 true。 */
  pauseWhenOffline?: boolean
  /** 失败时是否指数退避，默认 true。 */
  backoffOnError?: boolean
}

/**
 * 可见性与网络感知的轮询：页面隐藏或网络离线时暂停，失败指数退避，卸载自动清理。
 *
 * tick 返回 true 表示成功（恢复基础间隔），false/抛错进入退避。
 * enabled 为 false 时不调度；enabled 或 interval 变化时重置计时。
 */
export function usePolling(
  enabled: boolean,
  tick: () => Promise<boolean | void> | boolean | void,
  options: UsePollingOptions = {},
) {
  const {
    intervalMs = DEFAULT_INTERVAL_MS,
    pauseWhenHidden = true,
    pauseWhenOffline = true,
    backoffOnError = true,
  } = options
  const tickRef = useRef(tick)
  const failureStreakRef = useRef(0)

  useEffect(() => {
    tickRef.current = tick
  })

  useEffect(() => {
    if (!enabled) {
      failureStreakRef.current = 0
      return
    }

    let cancelled = false
    let timer: number | undefined
    let running = false

    const isOffline = () => {
      return (
        pauseWhenOffline &&
        typeof navigator !== 'undefined' &&
        'onLine' in navigator &&
        navigator.onLine === false
      )
    }

    const delayFor = () => {
      if (!backoffOnError || failureStreakRef.current <= 0) return intervalMs
      // 第 n 次连续失败后等待 interval * 2^n（上限 MAX_BACKOFF_MS）。
      const factor = 2 ** failureStreakRef.current
      return Math.min(intervalMs * factor, MAX_BACKOFF_MS)
    }

    const schedule = () => {
      if (cancelled) return
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        void run()
      }, delayFor())
    }

    const run = async () => {
      if (cancelled || running) return
      if (pauseWhenHidden && typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        schedule()
        return
      }
      if (isOffline()) {
        schedule()
        return
      }
      running = true
      try {
        const result = await tickRef.current()
        if (result === false) {
          failureStreakRef.current += 1
        } else {
          failureStreakRef.current = 0
        }
      } catch {
        failureStreakRef.current += 1
      } finally {
        running = false
        schedule()
      }
    }

    const onVisibility = () => {
      if (document.visibilityState === 'visible' && !running && !isOffline()) {
        // 切回前台立即补一次，避免最长等一个完整间隔。
        window.clearTimeout(timer)
        void run()
      }
    }

    const onOnline = () => {
      if (!running && (!pauseWhenHidden || document.visibilityState === 'visible')) {
        // 网络恢复立即补一次
        window.clearTimeout(timer)
        void run()
      }
    }

    if (pauseWhenHidden && typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisibility)
    }
    if (pauseWhenOffline && typeof window !== 'undefined') {
      window.addEventListener('online', onOnline)
    }
    schedule()

    return () => {
      cancelled = true
      window.clearTimeout(timer)
      if (pauseWhenHidden && typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisibility)
      }
      if (pauseWhenOffline && typeof window !== 'undefined') {
        window.removeEventListener('online', onOnline)
      }
    }
  }, [backoffOnError, enabled, intervalMs, pauseWhenHidden, pauseWhenOffline])
}
