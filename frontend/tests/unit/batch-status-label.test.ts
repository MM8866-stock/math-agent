import { describe, expect, it } from 'vitest'
import { batchStatusLabel } from '@/features/imports/BatchManifest'

describe('批次状态文案', () => {
  it('跑完但有失败试卷时写明失败份数', () => {
    expect(batchStatusLabel({ status: 'completed', execution_status: 'completed', counts: { failed: 2, awaiting_review: 1 } }))
      .toBe('已完成（2 份失败）')
  })

  it.each([
    [{ status: 'completed', execution_status: 'completed', counts: { awaiting_review: 3 } }, '已完成'],
    [{ status: 'completed', execution_status: 'completed' }, '已完成'],
    [{ status: 'completed', execution_status: 'running', counts: { failed: 1 } }, '处理中'],
    [{ status: 'completed', execution_status: 'paused', counts: { failed: 1 } }, '已暂停'],
  ])('其余状态保持原文案 %#', (batch, expected) => {
    expect(batchStatusLabel(batch)).toBe(expected)
  })
})
