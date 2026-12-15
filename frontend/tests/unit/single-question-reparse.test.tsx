import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'

import { SingleQuestionReparseDialog } from '@/features/reviews/SingleQuestionReparseDialog'
import { MineruReuseStatus } from '@/features/reviews/MineruReuseStatus'
import { getReparsePreview, type ReparsePreviewDto } from '@/lib/api/paper-reviews'

vi.mock('@/lib/api/paper-reviews', () => ({ getReparsePreview: vi.fn() }))
const hash = 'a'.repeat(64)
const preview: ReparsePreviewDto = { available: true, reason: null, purpose: 'question_secondary_review', configuration_hash: hash, model_name: 'vision-model', process_policy_version: 1, parameters: { max_input_chars: 24000, max_output_tokens: 32768, timeout_seconds: 120, max_attempts: 1 } }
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

it.each([['reparse_completed'], ['vision_reparse_completed'], ['whole_reused']])('已完成的识别路线（%s）仍可直接重解析本题，不再有常态说明卡片', (status) => {
  const onReparse = vi.fn()
  render(<MineruReuseStatus evidence={{ reuse: { status, reason: '人工单题重解析' } }} onReparse={onReparse} />)
  const button = screen.getByRole('button', { name: '重解析本题' })
  expect(button).toBeEnabled()
  expect(button).toHaveAttribute('aria-busy', 'false')
  expect(button).toHaveTextContent('重解析本题')
  expect(screen.queryByLabelText('题目识别来源')).not.toBeInTheDocument()
  expect(screen.queryByText(/识别来源：/)).not.toBeInTheDocument()
  fireEvent.click(button)
  expect(onReparse).toHaveBeenCalledTimes(1)
})

it.each([
  ['没有 reuse 证据（如组卷网或普通裁剪 PDF）', {}],
  ['reuse 不是对象', { reuse: 'whole_reused' }],
  ['status 不是字符串', { reuse: { status: 1 } }],
])('传入重解析入口时，即使没有 reuse 证据（%s）也渲染可用按钮', (_label, evidence) => {
  const onReparse = vi.fn()
  render(<MineruReuseStatus evidence={evidence} onReparse={onReparse} />)
  const button = screen.getByRole('button', { name: '重解析本题' })
  expect(button).toBeEnabled()
  fireEvent.click(button)
  expect(onReparse).toHaveBeenCalledTimes(1)
})

it('组卷网来源在重解析弹窗中显示对应的原图材料说明', async () => {
  render(<SingleQuestionReparseDialog candidateId="q1" isZjw busy={false} onCancel={vi.fn()} onConfirm={vi.fn()} />)
  await screen.findByText('vision-model')
  expect(screen.getByRole('dialog', { name: '仅重解析本题' })).toHaveTextContent('直接读取本题已采集的原图材料')
  expect(screen.getByRole('dialog', { name: '仅重解析本题' })).not.toHaveTextContent('退回裁剪')
})

it('调用方没给重解析入口时不渲染按钮，也不留下空的来源卡片', () => {
  render(<MineruReuseStatus evidence={{ reuse: { status: 'needs_reparse', reason: '待重解析' } }} />)
  expect(screen.queryByRole('button', { name: '重解析本题' })).not.toBeInTheDocument()
  expect(screen.queryByLabelText('题目识别来源')).not.toBeInTheDocument()
})
