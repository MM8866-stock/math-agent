// 模块职责：本人待核对请求的内存优先状态与尽力存储；不自动发送任何请求。

'use client'

import { useCallback, useRef, useState } from 'react'
import { decodePending, encodePending, recoveryKey, type PendingReferenceRequest } from './recovery'

export interface ReferenceRecoveryState {
  pending: PendingReferenceRequest | null
  storageUnavailable: boolean
  invalidPending: boolean
}

/** 仅在真实 identity 已返回之后调用；损坏存储须由用户明确放弃，不会自动 POST。 */
export function readReferenceRecovery(ownerId: string): ReferenceRecoveryState {
  let raw: string | null
  try {
    raw = window.sessionStorage.getItem(recoveryKey(ownerId))
  } catch {
    return { pending: null, storageUnavailable: true, invalidPending: false }
  }
  const pending = raw === null ? null : decodePending(raw, ownerId)
  return { pending, storageUnavailable: false, invalidPending: raw !== null && pending === null }
}

export function useReferenceRecovery(ownerId: string, initial: ReferenceRecoveryState) {
  const [state, setState] = useState(initial)
  const memory = useRef(initial)

  const persist = useCallback((normalized: PendingReferenceRequest, raw: string): PendingReferenceRequest => {
    // 先保留独立规范对象，再尽力写存储；存储不可用不能改变 POST 的原载荷。
    let storageUnavailable = memory.current.storageUnavailable
    memory.current = { pending: normalized, invalidPending: false, storageUnavailable }
    try {
      window.sessionStorage.setItem(recoveryKey(ownerId), raw)
    } catch {
      storageUnavailable = true
    }
    const next = { pending: normalized, invalidPending: false, storageUnavailable }
    memory.current = next
    setState(next)
    return normalized
  }, [ownerId])

  const remember = useCallback((value: PendingReferenceRequest): PendingReferenceRequest => {
    const raw = encodePending(value)
    const normalized = decodePending(raw, ownerId)
    if (!normalized) throw new Error('待核对请求身份无效')
    const previous = memory.current
    if (previous.invalidPending || (previous.pending && encodePending(previous.pending) !== raw)) {
      throw new Error('请先核对或明确放弃原待办')
    }
    return persist(normalized, raw)
  }, [ownerId, persist])

  /** 仅供用户读取当前修订并明确确认后使用；同一条目的新请求原子替换旧待办。 */
  const replace = useCallback((expected: PendingReferenceRequest, value: PendingReferenceRequest): PendingReferenceRequest => {
    const previous = memory.current.pending
    if (memory.current.invalidPending || !previous || encodePending(previous) !== encodePending(expected)) {
      throw new Error('原待办已变化，未建立新请求')
    }
    const raw = encodePending(value)
    const normalized = decodePending(raw, ownerId)
    if (!normalized || previous.kind !== 'label' || normalized.kind !== 'label'
      || normalized.set_id !== previous.set_id || normalized.body.entry_id !== previous.body.entry_id
      || normalized.body.content_hash !== previous.body.content_hash
      || normalized.body.expected_version < previous.body.expected_version
      || normalized.body.request_key === previous.body.request_key) {
      throw new Error('新修订请求与原条目不一致')
    }
    return persist(normalized, raw)
  }, [ownerId, persist])

  const clear = useCallback((expected?: PendingReferenceRequest): boolean => {
    const previous = memory.current
    if (expected && (!previous.pending || encodePending(expected) !== encodePending(previous.pending))) return false
    let storageUnavailable = previous.storageUnavailable
    try {
      window.sessionStorage.removeItem(recoveryKey(ownerId))
    } catch {
      storageUnavailable = true
    }
    const next = { pending: null, invalidPending: false, storageUnavailable }
    memory.current = next
    setState(next)
    return true
  }, [ownerId])

  const current = useCallback(() => memory.current, [])
  return { state, remember, replace, clear, current }
}
