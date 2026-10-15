// 模块职责：前端自动化测试（frontend/tests/unit/import-actions-retry.test.tsx）。
/**
 * 模块职责：验证「重新审核失败题」按钮的可见性契约：
 * 仅终态、非取消/结果已删除，且服务端可恢复技术失败计数 > 0 时出现，旧响应缺字段按 0。
 */

import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { ImportActions } from '@/features/imports/ImportActions'
import type { ImportJobDto } from '@/lib/api'

function job(over: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: 'import-1',
    batch_id: 'batch-1',
    paper_id: 'paper-1',
    paper_title: '2026年徐汇期末',
    source: 'zjw',
    status: 'succeeded',
    stage: null,
    progress: 1,
    error_code: null,
    created_at: '2026-10-15T00:00:00Z',
    started_at: '2026-10-15T00:01:00Z',
    finished_at: '2026-10-15T00:05:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    ...over,
  }
}

function renderActions(over: Partial<ImportJobDto> = {}, props: Partial<Parameters<typeof ImportActions>[0]> = {}) {
  const onAction = vi.fn()
  render(
    <ImportActions
      job={job(over)}
      admin={false}
      busyAction={null}
      onAction={onAction}
      {...props}
    />,
  )
  return { onAction }
}

const retryButton = () => screen.queryByRole('button', { name: '重新审核失败题' })

describe('重新审核失败题入口可见性', () => {
  it.each([
    ['succeeded', 3, true],
    ['succeeded', 1, true],
    ['succeeded', 0, false],
    ['succeeded', undefined, false],
    ['succeeded', null, false],
    ['failed', 2, true],
    ['skipped_duplicate', 2, true],
    ['cancelled', 2, false],
    ['result_deleted', 2, false],
    ['running', 2, false],
    ['queued', 2, false],
    ['awaiting_region_review', 2, false],
  ])('状态 %s、计数 %s 时显示=%s', (status, count, expected) => {
    renderActions({ status, ai_review_retryable_count: count as number | undefined })
    if (expected) {
      expect(retryButton()).toBeVisible()
    } else {
      expect(retryButton()).not.toBeInTheDocument()
    }
  })

  it('普通用户也能重审自己任务的技术失败题，且不因此获得管理员动作', () => {
    const { onAction } = renderActions({ ai_review_retryable_count: 2 })
    expect(retryButton()).toBeVisible()
    expect(screen.queryByRole('button', { name: '重新解析' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '删除导入' })).not.toBeInTheDocument()
    fireEvent.click(retryButton()!)
    expect(onAction).toHaveBeenCalledWith('retry-ai-review')
  })

  it('忙碌或禁用时按钮不可点击', () => {
    const busy = renderActions({ ai_review_retryable_count: 2 }, { busyAction: 'retry-ai-review' })
    expect(screen.getByRole('button', { name: '提交中' })).toBeDisabled()
    expect(busy.onAction).not.toHaveBeenCalled()
    renderActions({ ai_review_retryable_count: 2 }, { disabled: true })
    expect(retryButton()).toBeDisabled()
  })
})
