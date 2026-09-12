'use client'

import { useEffect, useRef } from 'react'

const DEFAULT_INTERVAL_MS = 2000
const MAX_BACKOFF_MS = 30_000

interface UsePollingOptions {
  /** 正常轮询间隔，默认 2000ms。 */
  intervalMs?: number
  /** 页面不可见时暂停，默认 true。 */
  pauseWhenHidden?: boolean
  /** 失败时是否指数退避，默认 true。 */
  backoffOnError?: boolean
  /** 最大退避，默认保持既有 30 秒；监控页可显式选择 60 秒。 */
  maxBackoffMs?: number
  /** 启用后立即执行首次请求，默认 false。 */
  immediate?: boolean
}

/**
 * 可见性感知的轮询：页面隐藏时暂停，失败指数退避，卸载自动清理。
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
    backoffOnError = true,
    maxBackoffMs = MAX_BACKOFF_MS,
    immediate = false,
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
    failureStreakRef.current = 0

    let cancelled = false
    let timer: number | undefined
    let running = false

    const delayFor = () => {
      if (!backoffOnError || failureStreakRef.current <= 0) return intervalMs
      // 第 n 次连续失败后等待 interval * 2^n（显式上限）。
      const factor = 2 ** failureStreakRef.current
      return Math.min(intervalMs * factor, maxBackoffMs)
    }

    const schedule = () => {
      if (cancelled) return
      window.clearTimeout(timer)
      if (pauseWhenHidden && document.visibilityState === 'hidden') return
      timer = window.setTimeout(() => {
        void run()
      }, delayFor())
    }

    const run = async () => {
      if (cancelled || running) return
      if (pauseWhenHidden && document.visibilityState === 'hidden') {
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
      if (document.visibilityState === 'hidden') {
        window.clearTimeout(timer)
        return
      }
      if (document.visibilityState === 'visible' && !running) {
        // 切回前台立即补一次，避免最长等一个完整间隔。
        window.clearTimeout(timer)
        void run()
      }
    }

    if (pauseWhenHidden) {
      document.addEventListener('visibilitychange', onVisibility)
    }
    if (immediate) void run()
    else schedule()

    return () => {
      cancelled = true
      window.clearTimeout(timer)
      if (pauseWhenHidden) {
        document.removeEventListener('visibilitychange', onVisibility)
      }
    }
  }, [backoffOnError, enabled, immediate, intervalMs, maxBackoffMs, pauseWhenHidden])
}
