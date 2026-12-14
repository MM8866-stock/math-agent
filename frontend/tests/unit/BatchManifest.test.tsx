import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { BatchManifest } from '@/features/imports/BatchManifest'
import type { ZjwBatchDto } from '@/lib/api'

const batch: ZjwBatchDto = {
  batch_id: 'b1', status: 'completed', scanned_pages: 1, discovered: 2, new: 2,
  skipped: 0, restricted: 0, reason: null, cancel_requested: false, polling_url: '', dispatch_pending: false,
  items: [{ id: 'i1', source_order: 1, source_url: 'https://zujuan.xkw.com/test', paper_title: '失败试卷', status: 'failed', error_code: 'FAILED', error_detail: { message: '识别失败' } }],
}

describe('BatchManifest', () => {
  it('requires a fresh, explicit acknowledgement before resubmitting a stopped item', async () => {
    const item = { ...batch.items![0], paper_id: 'p1', job_id: 'j1', updated_at: '2026-12-14T12:30:11.250012+08:00',
      error_code: 'ZJW_ASSET_UNAVAILABLE', error_detail: { message: '第 8 题答案解析图请求失败（HTTP 404）', retryable: false } }
    const action = vi.fn()
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    try {
      render(<BatchManifest batch={{ ...batch, execution_status: 'paused', items: [item] }}
        onAction={action} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
      const button = screen.getByRole('button', { name: '核对后重试' })
      await userEvent.click(button)
      expect(action).not.toHaveBeenCalled()
      await userEvent.click(button)
      expect(action).toHaveBeenCalledWith('retry', 'i1', item.updated_at)
    } finally {
      confirm.mockRestore()
    }
  })

  it.each([false, true])('explains a fresh extraction before retrying a deleted import (truncated: %s)', async (truncated) => {
    const item = { ...batch.items![0], id: 'deleted', job_id: null, paper_id: null,
      error_code: truncated ? 'ZJW_SOURCE_RESTRICTED' : 'BATCH_ITEM_ORPHANED', error_detail: null }
    const paused = { ...batch, execution_status: 'paused' as const, current_item: item,
      items_truncated: truncated, items: truncated ? [] : [item] }
    const action = vi.fn()
    const props = { batch: paused, onAction: action, onCancelDiscovery: vi.fn(), onClose: vi.fn() }
    const { rerender } = render(<BatchManifest {...props} />)
    expect(screen.getByText(/费用|计费/)).toBeVisible()
    expect(screen.queryByText(/暂无详细原因/)).not.toBeInTheDocument()
    expect(action).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: '重建并重试' }))
    expect(action).toHaveBeenCalledExactlyOnceWith('rebuild', 'deleted')
    rerender(<BatchManifest {...props} busy />)
    expect(screen.getByRole('button', { name: '重建并重试' })).toBeDisabled()
  })
  it('keeps normal retry when the task and paper are present', () => {
    const item = { ...batch.items![0], paper_id: 'p1', job_id: 'j1' }
    render(<BatchManifest batch={{ ...batch, execution_status: 'paused', items: [item] }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getByRole('button', { name: '重试' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: '重建并重试' })).not.toBeInTheDocument()
  })
  it.each([
    ['idle', ['开始处理']], ['running', ['取消处理']], ['paused', ['继续处理', '重试', '取消处理']],
    ['completed', []], ['cancelled', []],
  ] as const)('%s exposes only its execution actions', (status, expected) => {
    render(<BatchManifest batch={{ ...batch, execution_status: status }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    for (const label of ['开始处理', '取消处理', '继续处理', '重试']) {
      expect(Boolean(screen.queryByRole('button', { name: label }))).toBe((expected as readonly string[]).includes(label))
    }
    expect(screen.getByText(/识别失败/)).toBeVisible()
  })
  it('prevents starting before discovery completes and preserves discovery cancellation', () => {
    render(<BatchManifest batch={{ ...batch, status: 'running', execution_status: 'idle' }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getByRole('button', { name: '开始处理' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '取消自动采集' })).toBeEnabled()
  })
  it('tolerates old responses without execution fields', () => {
    render(<BatchManifest batch={{ ...batch, items: undefined }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getByText('总试卷数：2')).toBeVisible()
    expect(screen.queryByRole('button', { name: '开始处理' })).not.toBeInTheDocument()
  })
  it('retries the exact failed item and shows truncation and current item', async () => {
    const action = vi.fn()
    render(<BatchManifest batch={{ ...batch, execution_status: 'paused', items_truncated: true, current_item: batch.items![0] }} onAction={action} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getAllByRole('button', { name: '重试' })).toHaveLength(1)
    await userEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(action).toHaveBeenCalledWith('retry', 'i1')
    expect(screen.getByText(/仅展示前 200 项/)).toBeVisible()
    expect(screen.getByText('当前处理项：失败试卷')).toBeVisible()
  })
  it('FIX-A cancels a paused batch through the existing action channel', async () => {
    const action = vi.fn()
    render(<BatchManifest batch={{ ...batch, execution_status: 'paused' }} onAction={action} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    await userEvent.click(screen.getByRole('button', { name: '取消处理' }))
    expect(action).toHaveBeenCalledWith('cancel')
  })
  it('FIX-B retries the failed current item outside the truncated manifest', async () => {
    const action = vi.fn()
    const current = { ...batch.items![0], id: 'item-201', source_order: 201 }
    render(<BatchManifest batch={{ ...batch, execution_status: 'paused', items: [], items_truncated: true, current_item: current }} onAction={action} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    await userEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(action).toHaveBeenCalledWith('retry', 'item-201')
    expect(screen.getByText(/识别失败/)).toBeVisible()
  })
  it.each(['completed', 'cancelled', 'running', 'idle'] as const)('FIX-B keeps fallback retry hidden when execution is %s', (status) => {
    render(<BatchManifest batch={{ ...batch, execution_status: status, items: [], current_item: batch.items![0] }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument()
  })
  it('disables paused cancellation and fallback retry while busy', () => {
    render(<BatchManifest busy batch={{ ...batch, execution_status: 'paused', items: undefined, current_item: batch.items![0] }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getByRole('button', { name: '取消处理' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '重试' })).toBeDisabled()
  })
  it.each([
    { label: 'discovery cancelled', patch: { status: 'cancelled', execution_status: 'idle' } as const },
    { label: 'execution cancelled', patch: { status: 'completed', execution_status: 'cancelled' } as const },
  ])('shows delete action for $label batch when onDelete is provided', async ({ patch }) => {
    const onDelete = vi.fn()
    render(<BatchManifest batch={{ ...batch, ...patch }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} onDelete={onDelete} />)
    expect(screen.queryByRole('button', { name: '开始处理' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '删除批次' }))
    expect(onDelete).toHaveBeenCalledTimes(1)
  })
  it.each(['idle', 'running', 'paused', 'completed'] as const)('hides delete action for non-cancelled execution %s', (status) => {
    render(<BatchManifest batch={{ ...batch, execution_status: status }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} onDelete={vi.fn()} />)
    expect(screen.queryByRole('button', { name: '删除批次' })).not.toBeInTheDocument()
  })
})
