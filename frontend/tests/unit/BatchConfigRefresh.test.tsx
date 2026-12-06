import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { BatchConfigRefresh } from '@/features/imports/BatchConfigRefresh'

const api = vi.hoisted(() => ({ preview: vi.fn(), refresh: vi.fn() }))
vi.mock('@/lib/api', () => ({ previewZjwBatchConfigRefresh: api.preview, refreshZjwBatchConfig: api.refresh }))
vi.mock('@/features/imports/ExecutionConfig', () => ({ ExecutionConfigComparison: () => <div>配置对照</div> }))
const preview = { version: 5, eligible_count: 3, include_failed: false, failed_count: 0, original: {}, current: {}, current_error: null, confirmation_token: 'token' }

describe('batch configuration refresh', () => {
  beforeEach(() => { vi.clearAllMocks(); api.preview.mockResolvedValue(preview) })
  it('previews without writes and cancellation does not save', async () => {
    const close = vi.fn()
    render(<BatchConfigRefresh batchId="batch" onUpdated={vi.fn()} onClose={close} />)
    await screen.findByText('将更新 3 个尚未开始的条目')
    expect(api.preview).toHaveBeenCalledTimes(1)
    expect(api.refresh).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: '取消刷新' }))
    expect(close).toHaveBeenCalledTimes(1)
    expect(api.refresh).not.toHaveBeenCalled()
  })
  it('requires a valid preview before saving', async () => {
    api.preview.mockResolvedValue({ ...preview, current: null, confirmation_token: null, current_error: '不可用' })
    render(<BatchConfigRefresh batchId="batch" onUpdated={vi.fn()} onClose={vi.fn()} />)
    await screen.findByText('当前配置不可用：不可用')
    expect(screen.getByRole('button', { name: /确认刷新配置/ })).toBeDisabled()
    expect(api.refresh).not.toHaveBeenCalled()
  })
  it('saves once and requires rereading after an error', async () => {
    api.refresh.mockRejectedValueOnce(new Error('conflict'))
    render(<BatchConfigRefresh batchId="batch" onUpdated={vi.fn()} onClose={vi.fn()} />)
    await screen.findByText('将更新 3 个尚未开始的条目')
    await userEvent.click(screen.getByRole('button', { name: /确认刷新配置/ }))
    await screen.findByText(/保存未确认/)
    expect(api.refresh).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: /确认刷新配置/ })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: '重新读取预览' }))
    await waitFor(() => expect(api.preview).toHaveBeenCalledTimes(2))
    expect(api.refresh).toHaveBeenCalledTimes(1)
  })
  it('includes failed items only after an explicit reload of the widened preview', async () => {
    api.preview.mockResolvedValueOnce({ ...preview, eligible_count: 1, failed_count: 2 })
    api.preview.mockResolvedValueOnce({ ...preview, eligible_count: 3, failed_count: 2, include_failed: true, confirmation_token: 'widened' })
    api.refresh.mockResolvedValue({ id: 'batch' })
    render(<BatchConfigRefresh batchId="batch" onUpdated={vi.fn()} onClose={vi.fn()} />)
    await screen.findByText('将更新 1 个尚未开始的条目')
    expect(api.preview).toHaveBeenLastCalledWith('batch', false)
    await userEvent.click(screen.getByRole('checkbox', { name: /同时刷新 2 个失败条目/ }))
    await screen.findByText('将更新 3 个条目（含失败条目）')
    expect(api.preview).toHaveBeenLastCalledWith('batch', true)
    await userEvent.click(screen.getByRole('button', { name: /确认刷新配置/ }))
    await waitFor(() => expect(api.refresh).toHaveBeenCalledTimes(1))
    expect(api.refresh.mock.calls[0][1]).toMatchObject({ include_failed: true, confirmation_token: 'widened' })
  })
})
