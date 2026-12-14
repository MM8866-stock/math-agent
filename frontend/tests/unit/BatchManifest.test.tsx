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
  it('displays failed item details and task link without item retry buttons', () => {
    const item = { ...batch.items![0], paper_id: 'p1', job_id: 'j1',
      error_code: 'ZJW_ASSET_UNAVAILABLE', error_detail: { message: '第 8 题答案解析图请求失败（HTTP 404）', retryable: false } }
    render(<BatchManifest batch={{ ...batch, execution_status: 'paused', items: [item] }}
      onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getByText(/第 8 题答案解析图请求失败/)).toBeVisible()
    expect(screen.getByRole('link', { name: '查看任务' })).toHaveAttribute('href', '/imports?job=j1')
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '核对后重试' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '重建并重试' })).not.toBeInTheDocument()
  })

  it.each([
    ['idle', ['开始处理']], ['running', ['取消处理']], ['paused', ['继续处理', '取消处理']],
    ['completed', []], ['cancelled', []],
  ] as const)('%s exposes only batch execution actions', (status, expected) => {
    render(<BatchManifest batch={{ ...batch, execution_status: status }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    for (const label of ['开始处理', '取消处理', '继续处理']) {
      expect(Boolean(screen.queryByRole('button', { name: label }))).toBe((expected as readonly string[]).includes(label))
    }
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument()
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

  it('shows truncation notice and failed current item outside the first 200 items', () => {
    const current = { ...batch.items![0], id: 'item-201', source_order: 201, job_id: 'job-201' }
    render(<BatchManifest batch={{ ...batch, execution_status: 'paused', items: [], items_truncated: true, current_item: current }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getByText(/仅展示前 200 项/)).toBeVisible()
    expect(screen.getByText('当前处理项：失败试卷')).toBeVisible()
    expect(screen.getByText(/识别失败/)).toBeVisible()
    expect(screen.getByRole('link', { name: '查看任务' })).toHaveAttribute('href', '/imports?job=job-201')
  })

  it('FIX-A cancels a paused batch through the existing action channel', async () => {
    const action = vi.fn()
    render(<BatchManifest batch={{ ...batch, execution_status: 'paused' }} onAction={action} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    await userEvent.click(screen.getByRole('button', { name: '取消处理' }))
    expect(action).toHaveBeenCalledWith('cancel')
  })

  it('disables paused cancellation while busy', () => {
    render(<BatchManifest busy batch={{ ...batch, execution_status: 'paused', items: undefined, current_item: batch.items![0] }} onAction={vi.fn()} onCancelDiscovery={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getByRole('button', { name: '取消处理' })).toBeDisabled()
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
