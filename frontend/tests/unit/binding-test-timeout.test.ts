// 模块职责：前端自动化测试（frontend/tests/unit/binding-test-timeout.test.ts）。

import { describe, expect, it } from 'vitest'

import { bindingTestTimeoutMs } from '@/lib/api/settings'

// 绑定没给有效预算时：后端按 30 秒兜底，前端再加 15 秒余量。
const FALLBACK_MS = 30 * 1000 + 15 * 1000

describe('绑定测试的前端超时', () => {
  it('按绑定自己的预算并留出余量', () => {
    expect(bindingTestTimeoutMs({ timeout_seconds: 90 })).toBe(105_000)
  })

  it('绑定预算等于网关默认 30 秒时仍留余量', () => {
    expect(bindingTestTimeoutMs({ timeout_seconds: 30 })).toBe(45_000)
  })

  it('绑定预算超过后端上限 300 秒时按上限封顶', () => {
    expect(bindingTestTimeoutMs({ timeout_seconds: 600 })).toBe(300 * 1000 + 15_000)
    expect(bindingTestTimeoutMs({ timeout_seconds: 300 })).toBe(315_000)
  })

  it('缺少绑定参数或预算无效时按 30 秒兜底并留余量', () => {
    expect(bindingTestTimeoutMs(undefined)).toBe(FALLBACK_MS)
    expect(bindingTestTimeoutMs({})).toBe(FALLBACK_MS)
    expect(bindingTestTimeoutMs({ timeout_seconds: 0 })).toBe(FALLBACK_MS)
    expect(bindingTestTimeoutMs({ timeout_seconds: -5 })).toBe(FALLBACK_MS)
    expect(bindingTestTimeoutMs({ timeout_seconds: Number.NaN })).toBe(FALLBACK_MS)
    expect(bindingTestTimeoutMs({ timeout_seconds: '90' as unknown as number })).toBe(FALLBACK_MS)
  })
})
