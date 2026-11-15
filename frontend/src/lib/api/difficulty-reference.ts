// 模块职责：本人参考批次 API；严格校验请求和回执，保持同键载荷，不自动重发。

import { isUuid } from '@/features/paper-composer/validation'
import type {
  CreateReferenceInput,
  CreateReferenceResult,
  LabelInput,
  LabelResult,
  ReferenceList,
  ReferenceView,
} from '@/features/difficulty-reference/types'
import {
  parseCreateReferenceInput,
  parseLabelInput,
  parseLabelResult,
  parseReferenceList,
  parseReferenceResult,
  parseReferenceView,
} from '@/features/difficulty-reference/validation'
import { api } from './client'

function setPath(id: string): string {
  if (!isUuid(id)) throw new Error('参考批次ID无效')
  return `/difficulty-calibration/sets/${encodeURIComponent(id)}`
}

export async function createReferenceSet(body: CreateReferenceInput, signal?: AbortSignal): Promise<CreateReferenceResult> {
  const input = parseCreateReferenceInput(body)
  if (!input) throw new Error('创建参考批次请求无效')
  const value: unknown = (await api.post('/difficulty-calibration/sets', input, { signal })).data
  const result = parseReferenceResult(value)
  if (!result || (result.reference_set && result.reference_set.course_scope !== input.course_scope)) {
    throw new Error('参考批次响应无效')
  }
  return result
}

export async function listReferenceSets(page: number, pageSize: number, signal?: AbortSignal): Promise<ReferenceList> {
  if (!Number.isSafeInteger(page) || page < 1 || !Number.isSafeInteger(pageSize) || pageSize < 1 || pageSize > 100) {
    throw new Error('参考列表分页无效')
  }
  const value: unknown = (await api.get('/difficulty-calibration/sets', {
    params: { page, page_size: pageSize }, signal,
  })).data
  const result = parseReferenceList(value)
  if (!result || result.page !== page || result.page_size !== pageSize) throw new Error('参考列表响应无效')
  return result
}

export async function getReferenceSet(id: string, signal?: AbortSignal): Promise<ReferenceView> {
  const value: unknown = (await api.get(setPath(id), { signal })).data
  const result = parseReferenceView(value)
  if (!result || result.reference_set.id !== id) throw new Error('参考详情响应无效')
  return result
}

export async function saveReferenceLabel(id: string, body: LabelInput, signal?: AbortSignal): Promise<LabelResult> {
  const path = setPath(id)
  const input = parseLabelInput(body)
  if (!input) throw new Error('人工标注请求无效')
  const value: unknown = (await api.post(`${path}/labels`, input, { signal })).data
  const result = parseLabelResult(value)
  if (!result || result.set_id !== id || result.entry_id !== input.entry_id || result.content_hash !== input.content_hash
    || result.label.version !== input.expected_version + 1) throw new Error('人工标注响应无效')
  return result
}

export function referenceFigureUrl(setId: string, entryId: string, figureId: string): string {
  if (!isUuid(entryId) || !isUuid(figureId)) throw new Error('参考图片ID无效')
  return `/api/v1${setPath(setId)}/entries/${encodeURIComponent(entryId)}/figures/${encodeURIComponent(figureId)}`
}
