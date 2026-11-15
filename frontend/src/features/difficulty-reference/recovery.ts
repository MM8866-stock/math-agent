// 模块职责：只保留本人规范请求的恢复载荷，不持久化题文、来源或凭据。

import { isRecord, isUuid } from '@/features/paper-composer/validation'
import type { CreateReferenceInput, LabelInput } from './types'
import { exactKeys, parseCreateReferenceInput, parseLabelInput } from './validation'

export type PendingCreate = { owner_id: string; kind: 'create'; body: CreateReferenceInput }
export type PendingLabel = { owner_id: string; kind: 'label'; set_id: string; body: LabelInput }
export type PendingReferenceRequest = PendingCreate | PendingLabel

function parsePending(value: unknown, ownerId: string): PendingReferenceRequest | null {
  if (!isUuid(ownerId) || !isRecord(value) || value.owner_id !== ownerId) return null
  if (value.kind === 'create' && exactKeys(value, ['owner_id', 'kind', 'body'])) {
    const body = parseCreateReferenceInput(value.body)
    return body ? { owner_id: ownerId, kind: 'create', body } : null
  }
  if (value.kind === 'label' && exactKeys(value, ['owner_id', 'kind', 'set_id', 'body']) && isUuid(value.set_id)) {
    const body = parseLabelInput(value.body)
    return body ? { owner_id: ownerId, kind: 'label', set_id: value.set_id, body } : null
  }
  return null
}

export function recoveryKey(ownerId: string): string {
  if (!isUuid(ownerId)) throw new Error('恢复身份无效')
  return `mathagent:difficulty-reference:v1:${ownerId}`
}

export function encodePending(value: PendingReferenceRequest): string {
  if (!isRecord(value) || !isUuid(value.owner_id)) throw new Error('待核对请求无效')
  const normalized = parsePending(value, value.owner_id)
  if (!normalized) throw new Error('待核对请求无效')
  // 序列化独立规范对象，理由先 trim；同一对象同时用于 POST，不从新表单重造。
  return JSON.stringify(normalized)
}

export function decodePending(raw: string, ownerId: string): PendingReferenceRequest | null {
  try {
    const value: unknown = JSON.parse(raw)
    return parsePending(value, ownerId)
  } catch {
    return null
  }
}

export function shouldApplyLabel(currentVersion: number, responseVersion: number): boolean {
  return Number.isSafeInteger(currentVersion) && currentVersion >= 0
    && Number.isSafeInteger(responseVersion) && responseVersion >= 1 && responseVersion >= currentVersion
}
