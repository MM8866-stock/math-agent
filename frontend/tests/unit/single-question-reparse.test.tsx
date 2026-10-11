import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'

import { SingleQuestionReparseDialog } from '@/features/reviews/SingleQuestionReparseDialog'
import { MineruReuseStatus } from '@/features/reviews/MineruReuseStatus'
import { getReparsePreview, type ReparsePreviewDto } from '@/lib/api/paper-reviews'

vi.mock('@/lib/api/paper-reviews', () => ({ getReparsePreview: vi.fn() }))
const hash = 'a'.repeat(64)
const preview: ReparsePreviewDto = { available: true, reason: null, purpose: 'question_extract_vision', configuration_hash: hash, model_name: 'vision-model', process_policy_version: 1, parameters: { max_input_chars: 24000, max_output_tokens: 32768, timeout_seconds: 120, max_attempts: 1 } }
const getPreview = vi.mocked(getReparsePreview)
const confirmButton = () => screen.getByRole('button', { name: '确认仅重解析本题' })
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}
beforeEach(() => { vi.resetAllMocks(); getPreview.mockResolvedValue(preview) })

it('加载时禁止提交，成功后展示实际预算并传摘要；快速重复点击只提交一次', async () => {
  const pending = deferred<ReparsePreviewDto>()
  getPreview.mockReturnValue(pending.promise)
  const submitted = deferred<void>()
  const onConfirm = vi.fn(() => submitted.promise)
  render(<SingleQuestionReparseDialog candidateId="q1" busy={false} onCancel={vi.fn()} onConfirm={onConfirm} />)
  expect(confirmButton()).toBeDisabled()
  expect(getPreview).toHaveBeenCalledWith('q1', expect.any(AbortSignal))
  await act(async () => pending.resolve(preview))
  expect(screen.getByLabelText('本次视觉配置')).toHaveTextContent('24000 字符')
  fireEvent.click(confirmButton())
  fireEvent.click(screen.getByRole('button', { name: '提交中' }))
  expect(onConfirm).toHaveBeenCalledExactlyOnceWith(hash)
  expect(screen.getByRole('button', { name: '返回' })).toBeDisabled()
  await act(async () => submitted.resolve())
})

it.each([
  { ...preview, available: false, reason: '模型未启用' },
  { ...preview, configuration_hash: null },
  { ...preview, model_name: null },
  { ...preview, parameters: null },
  { ...preview, parameters: { ...preview.parameters!, max_attempts: 2 } },
])('配置不可用或字段不完整时不能提交 %#', async value => {
  getPreview.mockResolvedValue(value)
  const onConfirm = vi.fn()
  render(<SingleQuestionReparseDialog candidateId="q1" busy={false} onCancel={vi.fn()} onConfirm={onConfirm} />)
  await screen.findByRole('alert')
  expect(confirmButton()).toBeDisabled()
  expect(onConfirm).not.toHaveBeenCalled()
})

it('预览失败可显式重新读取，不自动提交', async () => {
  getPreview.mockRejectedValueOnce(new Error('offline'))
  const onConfirm = vi.fn()
  render(<SingleQuestionReparseDialog candidateId="q1" busy={false} onCancel={vi.fn()} onConfirm={onConfirm} />)
  await screen.findByRole('alert')
  expect(confirmButton()).toBeDisabled()
  await userEvent.click(screen.getByRole('button', { name: '重新读取配置' }))
  await screen.findByText('vision-model')
  expect(confirmButton()).toBeEnabled()
  expect(getPreview).toHaveBeenCalledTimes(2)
  expect(onConfirm).not.toHaveBeenCalled()
})

it('关闭后中止预览；按身份重挂载后迟到响应不能覆盖新题配置', async () => {
  const old = deferred<ReparsePreviewDto>()
  getPreview.mockReturnValueOnce(old.promise).mockResolvedValueOnce({ ...preview, model_name: 'new-model', configuration_hash: 'b'.repeat(64) })
  const onConfirm = vi.fn().mockResolvedValue(undefined)
  const view = render(<SingleQuestionReparseDialog key="q1:v1" candidateId="q1" busy={false} onCancel={vi.fn()} onConfirm={onConfirm} />)
  const oldSignal = getPreview.mock.calls[0][1]!
  view.rerender(<SingleQuestionReparseDialog key="q2:v2" candidateId="q2" busy={false} onCancel={vi.fn()} onConfirm={onConfirm} />)
  expect(oldSignal.aborted).toBe(true)
  await screen.findByText('new-model')
  await act(async () => old.resolve(preview))
  expect(screen.queryByText('vision-model')).not.toBeInTheDocument()
  await userEvent.click(confirmButton())
  expect(onConfirm).toHaveBeenCalledExactlyOnceWith('b'.repeat(64))
  view.unmount()
  expect(getPreview.mock.calls[1][1]!.aborted).toBe(true)
})

it('Escape允许取消预览，忙碌时不能取消', async () => {
  const onCancel = vi.fn()
  const view = render(<SingleQuestionReparseDialog candidateId="q1" busy={false} onCancel={onCancel} onConfirm={vi.fn()} />)
  await waitFor(() => expect(confirmButton()).toBeEnabled())
  fireEvent.keyDown(window, { key: 'Escape' })
  expect(onCancel).toHaveBeenCalledTimes(1)
  view.rerender(<SingleQuestionReparseDialog candidateId="q1" busy onCancel={onCancel} onConfirm={vi.fn()} />)
  fireEvent.keyDown(window, { key: 'Escape' })
  expect(onCancel).toHaveBeenCalledTimes(1)
})

it.each([['reparse_completed', 'MinerU 单题重解析完成'], ['vision_reparse_completed', '视觉 LLM 单题重解析完成']])('识别来源保留实际路线 %s', (status, label) => {
  render(<MineruReuseStatus evidence={{ reuse: { status } }} />)
  expect(screen.getByLabelText('题目识别来源')).toHaveTextContent(`识别来源：${label}`)
})
