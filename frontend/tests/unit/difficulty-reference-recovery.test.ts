// 模块职责：前端自动化测试（frontend/tests/unit/difficulty-reference-recovery.test.ts）。
/**
 * 模块职责：验收难度参考批次的 sessionStorage 待核对请求恢复合同。
 *
 * 恢复只认精确 owner 键与精确 schema；损坏 JSON、旧 schema、带题文/JWT/来源字段的
 * 载荷必须拒绝且不产生网络请求。旧标注回执不得覆盖更高当前版本。
 */

import { describe, expect, it } from 'vitest'

import type { PendingReferenceRequest } from '@/features/difficulty-reference/recovery'
import { decodePending, encodePending, recoveryKey, shouldApplyLabel } from '@/features/difficulty-reference/recovery'

const UUID = (n: number) => `00000000-0000-0000-0000-${String(n).padStart(12, '0')}`
const OWNER = UUID(0xa1)
const OTHER_OWNER = UUID(0xa2)
const SET_ID = UUID(0xc1)
const ENTRY_ID = UUID(0xe1)
const REQUEST_KEY = UUID(0xb1)
const HASH = 'a'.repeat(64)

const CREATE_KEYS = ['owner_id', 'kind', 'body']
const LABEL_KEYS = ['owner_id', 'kind', 'set_id', 'body']
const CREATE_BODY_KEYS = ['request_key', 'course_scope']
const LABEL_BODY_KEYS = [
  'request_key',
  'entry_id',
  'content_hash',
  'expected_version',
  'grade',
  'reason',
  'contaminated',
  'content_error',
  'solution_conflict',
]

function createPending(owner = OWNER): PendingReferenceRequest {
  return {
    owner_id: owner,
    kind: 'create',
    body: { request_key: REQUEST_KEY, course_scope: 'hs_required' },
  }
}

function labelPending(owner = OWNER): PendingReferenceRequest {
  return {
    owner_id: owner,
    kind: 'label',
    set_id: SET_ID,
    body: {
      request_key: REQUEST_KEY,
      entry_id: ENTRY_ID,
      content_hash: HASH,
      expected_version: 0,
      grade: 'uncertain',
      reason: '首次判断未定',
      contaminated: false,
      content_error: false,
      solution_conflict: false,
    },
  }
}

function pending(value: unknown): PendingReferenceRequest {
  return value as PendingReferenceRequest
}

describe('recoveryKey', () => {
  it('固定 owner 键前缀与精确 UUID', () => {
    expect(recoveryKey(OWNER)).toBe(`mathagent:difficulty-reference:v1:${OWNER}`)
    expect(recoveryKey(OTHER_OWNER)).toBe(`mathagent:difficulty-reference:v1:${OTHER_OWNER}`)
  })

  it('非法 owner 直接拒绝，不回退到全局键', () => {
    for (const bad of ['', 'not-a-uuid', '00000000-0000-0000-0000-0000000000a', null, undefined, 1]) {
      expect(() => recoveryKey(bad as string)).toThrow('恢复身份无效')
    }
  })
})

describe('encodePending / decodePending', () => {
  it('create 与 label 载荷可往返且保持原身份', () => {
    for (const value of [createPending(), labelPending()]) {
      const raw = encodePending(value)
      expect(decodePending(raw, OWNER)).toEqual(value)
    }
  })

  it('同 key 同 body 重编码逐字节一致', () => {
    const first = encodePending(createPending())
    const second = encodePending(createPending())
    expect(second).toBe(first)
    expect(decodePending(second, OWNER)).toEqual(decodePending(first, OWNER))
  })

  it('不同 owner 双向拒绝恢复', () => {
    expect(decodePending(encodePending(createPending(OWNER)), OTHER_OWNER)).toBeNull()
    expect(decodePending(encodePending(labelPending(OTHER_OWNER)), OWNER)).toBeNull()
    expect(decodePending(encodePending(createPending(OWNER)), 'not-a-uuid')).toBeNull()
  })

  it('损坏或非对象 JSON 返回 null，不抛错', () => {
    for (const raw of ['', '{', 'null', '[]', '"pending"', '{"owner_id":', '{"kind":"create"}']) {
      expect(decodePending(raw, OWNER)).toBeNull()
    }
  })

  it('pending 顶层必须精确键集合，kind 必须已知', () => {
    const base = JSON.parse(encodePending(createPending())) as Record<string, unknown>
    expect(decodePending(JSON.stringify({ ...base, extra: 1 }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ ...base, kind: 'unknown' }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ owner_id: OWNER, kind: 'create' }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ ...base, set_id: SET_ID }), OWNER)).toBeNull()

    const labelBase = JSON.parse(encodePending(labelPending())) as Record<string, unknown>
    expect(decodePending(JSON.stringify({ ...labelBase, extra: 1 }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ owner_id: OWNER, kind: 'label', body: labelBase.body }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ ...labelBase, set_id: 'not-a-uuid' }), OWNER)).toBeNull()
  })

  it('拒绝旧 schema / camelCase / 包装层', () => {
    const legacyCreate = {
      ownerId: OWNER,
      kind: 'create',
      body: { requestKey: REQUEST_KEY, courseScope: 'hs_required' },
    }
    expect(decodePending(JSON.stringify(legacyCreate), OWNER)).toBeNull()

    const legacyLabel = {
      owner_id: OWNER,
      kind: 'label',
      set_id: SET_ID,
      body: {
        request_key: REQUEST_KEY,
        entry_id: ENTRY_ID,
        content_hash: HASH,
        expectedVersion: 0,
        grade: 'uncertain',
        reason: '旧字段',
        contaminated: false,
        content_error: false,
        solution_conflict: false,
      },
    }
    expect(decodePending(JSON.stringify(legacyLabel), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ result: legacyLabel }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ ...labelPending(), version: 1 }), OWNER)).toBeNull()
  })

  it('拒绝旧 schema 或非法 body 字段（hash/理由/布尔/版本/ID）', () => {
    const label = labelPending()
    const labelRaw = JSON.parse(encodePending(label)) as { body: Record<string, unknown> }

    expect(decodePending(JSON.stringify({ ...labelRaw, body: { ...labelRaw.body, content_hash: 'A'.repeat(64) } }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ ...labelRaw, body: { ...labelRaw.body, reason: 'x'.repeat(601) } }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ ...labelRaw, body: { ...labelRaw.body, contaminated: 1 } }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ ...labelRaw, body: { ...labelRaw.body, expected_version: -1 } }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ ...labelRaw, body: { ...labelRaw.body, entry_id: 'not-a-uuid' } }), OWNER)).toBeNull()

    const createRaw = JSON.parse(encodePending(createPending())) as { body: Record<string, unknown> }
    expect(decodePending(JSON.stringify({ ...createRaw, body: { ...createRaw.body, owner_id: OWNER } }), OWNER)).toBeNull()
    expect(decodePending(JSON.stringify({ ...createRaw, body: { ...createRaw.body, seed: 'b'.repeat(64) } }), OWNER)).toBeNull()
  })

  it('decode 用 parseLabelInput 规范化理由（trim）', () => {
    const raw = JSON.stringify({
      owner_id: OWNER,
      kind: 'label',
      set_id: SET_ID,
      body: {
        request_key: REQUEST_KEY,
        entry_id: ENTRY_ID,
        content_hash: HASH,
        expected_version: 0,
        grade: 'hard',
        reason: '  已核对  ',
        contaminated: false,
        content_error: false,
        solution_conflict: false,
      },
    })
    const decoded = decodePending(raw, OWNER)
    expect(decoded).not.toBeNull()
    expect(decoded?.kind).toBe('label')
    if (decoded?.kind === 'label') expect(decoded.body.reason).toBe('已核对')
  })
})

describe('encodePending 白名单', () => {
  it('只序列化 owner/kind/set/规范 body，不夹带题文、来源、模型或 JWT', () => {
    const raw = encodePending(labelPending())
    const value = JSON.parse(raw) as Record<string, unknown>
    expect(Object.keys(value).sort()).toEqual([...LABEL_KEYS].sort())
    expect(Object.keys(value.body as Record<string, unknown>).sort()).toEqual([...LABEL_BODY_KEYS].sort())

    const text = raw.toLowerCase()
    for (const forbidden of [
      'stem_text',
      'answer_text',
      'solution_text',
      'notes_text',
      'source_title',
      'source_url',
      'difficulty_score',
      'model_snapshot',
      'snapshot',
      'jwt',
      'token',
      'authorization',
      'metadata',
    ]) {
      expect(text).not.toContain(forbidden)
    }

    const createRaw = encodePending(createPending())
    const createValue = JSON.parse(createRaw) as Record<string, unknown>
    expect(Object.keys(createValue).sort()).toEqual([...CREATE_KEYS].sort())
    expect(Object.keys(createValue.body as Record<string, unknown>).sort()).toEqual([...CREATE_BODY_KEYS].sort())
  })

  it('含题文/JWT/额外字段的 pending 不能编码', () => {
    const label = labelPending()
    if (label.kind !== 'label') throw new Error('fixture')
    const withStem = pending({
      ...label,
      body: { ...label.body, stem_text: '不得持久化题文' },
    })
    expect(() => encodePending(withStem)).toThrow('待核对请求无效')

    const withJwt = pending({
      ...label,
      body: { ...label.body, jwt: 'token' },
    })
    expect(() => encodePending(withJwt)).toThrow('待核对请求无效')

    expect(() => encodePending(pending({ ...label, owner_id: 'not-a-uuid' }))).toThrow('待核对请求无效')
    expect(() => encodePending(pending({ ...label, extra: 1 }))).toThrow('待核对请求无效')
  })
})

describe('shouldApplyLabel', () => {
  it('旧回执不覆盖当前版本，同版/更高版可应用', () => {
    expect(shouldApplyLabel(2, 1)).toBe(false)
    expect(shouldApplyLabel(2, 2)).toBe(true)
    expect(shouldApplyLabel(2, 3)).toBe(true)
    expect(shouldApplyLabel(0, 1)).toBe(true)
    expect(shouldApplyLabel(0, 0)).toBe(false)
  })

  it('拒绝非安全整数、负数、小数与字符串', () => {
    for (const [current, response] of [
      [1.5, 2],
      [2, 1.5],
      [2, 0],
      [-1, 1],
      [Number.MAX_SAFE_INTEGER + 1, 2],
      ['2', 2],
      [2, '2'],
      [Number.NaN, 2],
      [2, Number.NaN],
      [2, Number.POSITIVE_INFINITY],
    ] as Array<[number, number]>) {
      expect(shouldApplyLabel(current, response)).toBe(false)
    }
  })
})
