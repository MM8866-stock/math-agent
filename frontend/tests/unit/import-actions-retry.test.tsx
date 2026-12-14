// 模块职责：前端自动化测试（frontend/tests/unit/import-actions-retry.test.tsx）。
/**
 * 模块职责：验证导入任务重审和删除按钮的可见性与动作。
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

describe('管理员删除导入入口', () => {
  it.each(['failed', 'cancelled', 'skipped_duplicate', 'result_deleted'])('状态 %s 只提供删除导入', (status) => {
    const { onAction } = renderActions({ status }, { admin: true })
    expect(screen.queryByRole('button', { name: '删除历史结果' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '删除导入' }))
    expect(onAction).toHaveBeenCalledWith('delete-import')
  })

  it('成功任务同时提供删除历史结果和删除导入', () => {
    const { onAction } = renderActions({ status: 'succeeded' }, { admin: true })
    expect(screen.getByRole('button', { name: '删除导入' })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '删除历史结果' }))
    expect(onAction).toHaveBeenCalledWith('delete-result')
  })
})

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

describe('失败任务重试入口按服务端投影切换', () => {
  it('retry_action 为 job 时显示「重试失败阶段」并触发 retry', () => {
    const { onAction } = renderActions({ status: 'failed', retry_action: 'job' })
    fireEvent.click(screen.getByRole('button', { name: '重试失败阶段' }))
    expect(onAction).toHaveBeenCalledWith('retry')
  })

  it('retry_action 为 batch_item 且带 retry_target 时显示「重试失败阶段」并触发 retry', () => {
    const { onAction } = renderActions({
      status: 'failed',
      retry_action: 'batch_item',
      batch_id: 'batch-1',
      retry_target: {
        batch_id: 'batch-1',
        item_id: 'item-1',
        failure_at: '2026-12-14T15:51:40+00:00',
        requires_confirmation: true,
        resumes_batch: true,
      },
    })
    fireEvent.click(screen.getByRole('button', { name: '重试失败阶段' }))
    expect(onAction).toHaveBeenCalledWith('retry')
  })

  it('retry_action 为 none 或缺少 retry_target 时不显示重试按钮', () => {
    renderActions({ status: 'failed', retry_action: 'none', batch_id: 'batch-1' })
    expect(screen.queryByRole('button', { name: '重试失败阶段' })).not.toBeInTheDocument()
    renderActions({ status: 'failed', retry_action: 'batch_item', batch_id: 'batch-1', retry_target: null })
    expect(screen.queryByRole('button', { name: '重试失败阶段' })).not.toBeInTheDocument()
  })

  it('batch_retry_queued 为 true 时隐藏重试和管理员终态操作按钮', () => {
    renderActions(
      {
        status: 'failed',
        batch_retry_queued: true,
        retry_action: 'none',
        batch_id: 'batch-1',
        ai_review_retryable_count: 2,
      },
      { admin: true },
    )
    expect(screen.queryByRole('button', { name: '重试失败阶段' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '重新审核失败题' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '重新解析' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '删除导入' })).not.toBeInTheDocument()
  })
})
