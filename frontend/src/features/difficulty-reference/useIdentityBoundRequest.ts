// 模块职责：本人请求的身份核对、取消和单次执行；不包含取题或表单业务，不自动重试。

'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { getComposerIdentity } from '@/lib/api/paper-composer'
import { useLatestRequest } from '@/lib/hooks/useLatestRequest'
import { referenceFailure, type ReferenceFailure } from './view-models'

export function useIdentityBoundRequest(ownerId: string, onIdentityChanged: () => void) {
  const latest = useLatestRequest()
  const controller = useRef<AbortController | null>(null)
  const busyRef = useRef(false)
  const [busy, setBusy] = useState(false)
  const [checkingIdentity, setCheckingIdentity] = useState(false)
  const [identityConfirmed, setIdentityConfirmed] = useState(true)
  const [failure, setFailure] = useState<ReferenceFailure | null>(null)

  useEffect(() => () => {
    latest.invalidate()
    controller.current?.abort()
  }, [latest])

  const execute = useCallback(async <T,>(
    operation: (signal: AbortSignal) => Promise<T>,
    receive: (result: T) => void,
    kind: 'read' | 'create' | 'label',
    rejected?: (failure: ReferenceFailure) => void,
  ): Promise<void> => {
    if (busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setFailure(null)
    setIdentityConfirmed(false)
    setCheckingIdentity(true)
    const request = latest.next()
    const abort = new AbortController()
    controller.current = abort
    try {
      const before = await getComposerIdentity(abort.signal)
      if (!request.isCurrent()) return
      if (before.user_id !== ownerId) {
        onIdentityChanged()
        return
      }
      setCheckingIdentity(false)
      let outcome: { ok: true; value: T } | { ok: false; error: unknown }
      try {
        outcome = { ok: true, value: await operation(abort.signal) }
      } catch (error: unknown) {
        outcome = { ok: false, error }
      }
      if (!request.isCurrent()) return
      // 失败响应也必须重新确认身份；否则切换身份后的 404 会暴露旧题文和待办。
      setCheckingIdentity(true)
      const after = await getComposerIdentity(abort.signal)
      if (!request.isCurrent()) return
      if (after.user_id !== ownerId) {
        onIdentityChanged()
        return
      }
      setIdentityConfirmed(true)
      if (outcome.ok) receive(outcome.value)
      else {
        const next = referenceFailure(outcome.error, kind)
        if (next.authentication) onIdentityChanged()
        else { setFailure(next); rejected?.(next) }
      }
    } catch (error: unknown) {
      if (!request.isCurrent()) return
      const next = referenceFailure(error, 'read')
      if (next.authentication) onIdentityChanged()
      else setFailure({
        message: '登录身份尚未确认，旧内容暂不显示。原请求仍保留，请重新核对身份；不会自动提交。',
        conflict: false,
        authentication: false,
      })
    } finally {
      if (request.isCurrent()) {
        controller.current = null
        busyRef.current = false
        setCheckingIdentity(false)
        setBusy(false)
      }
    }
  }, [latest, ownerId, onIdentityChanged])

  const revalidate = useCallback(() => {
    if (busyRef.current) return
    // 窗口重新获得焦点时只核对身份，不重新载入题文、不丢同一人的草稿。
    void execute(async () => undefined, () => undefined, 'read')
  }, [execute])

  useEffect(() => {
    const visibility = () => {
      if (document.visibilityState === 'visible') revalidate()
    }
    window.addEventListener('focus', revalidate)
    document.addEventListener('visibilitychange', visibility)
    return () => {
      window.removeEventListener('focus', revalidate)
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [revalidate])

  const isBusy = useCallback(() => busyRef.current, [])
  const clearFailure = useCallback(() => setFailure(null), [])
  return { busy, checkingIdentity, identityConfirmed, failure, execute, isBusy, clearFailure, revalidate }
}
