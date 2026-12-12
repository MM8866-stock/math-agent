// 模块职责：前端自动化测试（frontend/tests/unit/usage-view-model.test.ts）。

import { describe, expect, it } from 'vitest'

import {
  formatCost,
  formatCallCost,
  formatCostOrPlaceholder,
  formatFullTokens,
  formatTokens,
  isMetadataUsage,
  toUsageStatusView,
} from '../../src/lib/view-models/usage'

describe('formatTokens', () => {
  it('keeps small counts readable and abbreviates large ones', () => {
    expect(formatTokens(0)).toBe('0')
    expect(formatTokens(9999)).toBe('9,999')
    expect(formatTokens(10_000)).toBe('10.0K')
    expect(formatTokens(15_000)).toBe('15.0K')
    expect(formatTokens(123_456)).toBe('123K')
    expect(formatTokens(1_234_567)).toBe('1.23M')
    expect(formatTokens(25_000_000)).toBe('25.0M')
    expect(formatTokens(150_000_000)).toBe('150M')
    expect(formatTokens(1_234_000_000)).toBe('1.23B')
  })

  it('shows a placeholder instead of zero when usage is unknown', () => {
    expect(formatTokens(null)).toBe('—')
    expect(formatTokens(undefined)).toBe('—')
    expect(formatFullTokens(null)).toBe('—')
    expect(formatFullTokens(1234567)).toBe('1,234,567')
  })
})

describe('formatCost', () => {
  it('converts micro-yuan to yuan and keeps small amounts visible', () => {
    expect(formatCost(3_412_000)).toBe('¥3.4120')
    expect(formatCost(100_000_000)).toBe('¥100.00')
    expect(formatCost(0)).toBe('¥0.0000')
    expect(formatCost(1)).toBe('¥0.000001')
    expect(formatCallCost({ cost_micros: 0, cost_status: 'known' })).toBe('¥0.0000')
    expect(formatCallCost({ cost_micros: null, cost_status: 'missing_usage' })).toBe('上游未返回用量')
    expect(formatCallCost({ cost_micros: null, cost_status: 'missing_rate' })).toBe('暂无适用的系统 API 单价')
  })

  it('returns null for unpriced calls so the caller can label them', () => {
    expect(formatCost(null)).toBeNull()
    expect(formatCostOrPlaceholder(null)).toBe('暂无可核算费用')
    expect(formatCostOrPlaceholder(3_412_000)).toBe('¥3.4120')
  })
})

describe('usage labels', () => {
  it('recognizes historical metadata runs from their recorded actions', () => {
    expect(isMetadataUsage([{ purpose: 'metadata_analyze' }])).toBe(true)
    expect(isMetadataUsage([{ purpose: 'metadata_review' }])).toBe(true)
    expect(isMetadataUsage([{ purpose: 'question_split' }])).toBe(false)
    expect(isMetadataUsage([])).toBe(false)
  })

  it('maps known statuses and falls back for unknown ones', () => {
    expect(toUsageStatusView('succeeded')).toEqual({ label: '成功', tone: 'success' })
    expect(toUsageStatusView('upstream_error')).toEqual({ label: '限流/服务端错误', tone: 'danger' })
    expect(toUsageStatusView('brand_new_status').label).toBe('其他错误')
  })

})
