// 模块职责：按已验证 owner 隔离的最小刷新记录及原键恢复，不缓存题文或凭证。

import { composerErrorCode, composerErrorStatus } from './errors'
import { hasCompleteSnapshots } from './snapshot'
import type { ComposerRecovery, RecoveryClient, RecoveryResult } from './types'
import {
  copyConditions,
  copySaveInput,
  isComposerConditions,
  isFreshPreview,
  isPaperView,
  isRecord,
  isSaveInput,
  isUuid,
} from './validation'

export type { ComposerRecovery, RecoveryClient, RecoveryResult } from './types'

function storageKey(ownerId: string): string {
  if (!isUuid(ownerId)) throw new Error('组卷恢复需要已验证的 UUID 用户身份')
  return `paper-composer:v1:${ownerId.toLowerCase()}`
}

function projectRecovery(value: unknown): ComposerRecovery | null {
  if (!isRecord(value) || value.version !== 1 || !isComposerConditions(value.draft)) return null
  if (value.previewId !== null && !isUuid(value.previewId)) return null

  let generation: ComposerRecovery['generation'] = null
  if (value.generation !== null) {
    if (!isRecord(value.generation)
      || !isUuid(value.generation.request_key)
      || !isComposerConditions(value.generation.conditions)) return null
    generation = {
      request_key: value.generation.request_key,
      conditions: copyConditions(value.generation.conditions),
    }
  }

  let pendingSave: ComposerRecovery['pendingSave'] = null
  if (value.pendingSave !== null) {
    if (!isRecord(value.pendingSave)
      || !isUuid(value.pendingSave.paperId)
      || value.pendingSave.paperId !== value.previewId
      || !isSaveInput(value.pendingSave.body)) return null
    pendingSave = {
      paperId: value.pendingSave.paperId,
      body: copySaveInput(value.pendingSave.body),
    }
  }

  return {
    version: 1,
    draft: copyConditions(value.draft),
    generation,
    previewId: value.previewId,
    pendingSave,
  }
}

function removeKey(storage: Storage, key: string): void {
  try {
    storage.removeItem(key)
  } catch {
    // Storage 可能被浏览器禁用；不把刷新增强功能变成页面阻塞。
  }
}

export function storeRecovery(storage: Storage, ownerId: string, value: ComposerRecovery): void {
  const key = storageKey(ownerId)
  const record = projectRecovery(value)
  if (record === null) {
    removeKey(storage, key)
    return
  }
  try {
    storage.setItem(key, JSON.stringify(record))
  } catch {
    // 只写经过显式投影的五个字段；存储失败时仍允许正常组卷。
  }
}

export function loadRecovery(storage: Storage, ownerId: string): ComposerRecovery | null {
  const key = storageKey(ownerId)
  try {
    const raw = storage.getItem(key)
    if (raw === null) return null
    const value: unknown = JSON.parse(raw)
    const record = projectRecovery(value)
    if (record === null) removeKey(storage, key)
    return record
  } catch {
    removeKey(storage, key)
    return null
  }
}

export function clearRecovery(storage: Storage, ownerId: string): void {
  removeKey(storage, storageKey(ownerId))
}

function expiredError(error: unknown): boolean {
  return composerErrorStatus(error) === 409 && composerErrorCode(error) === 'SNAPSHOT_EXPIRED'
}

export async function recoverPreview(
  storage: Storage,
  ownerId: string,
  client: RecoveryClient,
  signal?: AbortSignal,
): Promise<RecoveryResult | null> {
  const record = loadRecovery(storage, ownerId)
  if (record === null) return null
  if (record.previewId === null) return { status: 'pending', record }
  const recordKey = JSON.stringify(record)

  // 退出登录或新的恢复记录使旧请求失效，不能让迟到请求清掉或重建当前记录。
  function stillCurrent(): boolean {
    return !signal?.aborted && JSON.stringify(loadRecovery(storage, ownerId)) === recordKey
  }

  function invalid(reason: 'forbidden' | 'expired' | 'missing'): RecoveryResult | null {
    if (!stillCurrent()) return null
    clearRecovery(storage, ownerId)
    return { status: 'invalid', reason }
  }

  try {
    let paper: unknown
    let expectedState: 'saved' | 'preview' = 'saved'
    try {
      paper = await client.getPaper(record.previewId, signal)
    } catch (error: unknown) {
      if (composerErrorStatus(error) !== 404) throw error
      expectedState = 'preview'
      paper = await client.getPreview(record.previewId, signal)
    }
    if (!stillCurrent()) return null
    if (!isPaperView(paper) || paper.id !== record.previewId || paper.state !== expectedState
      || !hasCompleteSnapshots(paper)) {
      // HTTP 成功不证明响应可用，更不证明原保存失败；保留原五字段记录，只允许显式读回。
      return { status: 'unknown', record }
    }
    if (record.pendingSave !== null && (paper.preview_hash !== record.pendingSave.body.preview_hash
      || (paper.state === 'saved' && paper.title !== record.pendingSave.body.title))) {
      return { status: 'unknown', record }
    }
    if (paper.state === 'preview' && !isFreshPreview(paper)) return invalid('expired')
    const restored: ComposerRecovery = paper.state === 'saved'
      ? { ...record, pendingSave: null }
      : record
    if (paper.state === 'saved') storeRecovery(storage, ownerId, restored)
    return { status: 'restored', paper, record: restored }
  } catch (error: unknown) {
    if (signal?.aborted) return { status: 'network', record }
    const status = composerErrorStatus(error)
    if (status === 401 || status === 403) return invalid('forbidden')
    if (expiredError(error)) return invalid('expired')
    if (status === 404) return invalid('missing')
    // 网络、503、超时及 Abort 都保留原 request_key 和未决保存输入，不自动重抽。
    return { status: 'network', record }
  }
}
