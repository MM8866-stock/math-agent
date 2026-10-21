import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { NewImportDialog } from '@/features/imports/NewImportDialog'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const file = (name: string) => new File([`%PDF-test:${name}`], name, { type: 'application/pdf' })
function accepted(id: string, duplicate = false) {
  return { duplicate, job_id: id, batch_id: id, paper_id: id, paper_title: id, job_status: 'queued', polling_url: `/jobs/${id}` }
}
async function selectPdf(user: ReturnType<typeof userEvent.setup>, files: File[]) {
  await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
  await user.upload(screen.getByLabelText('选择 PDF 文件'), files)
  await waitFor(() => expect(screen.getByRole('button', { name: '开始导入' })).toBeEnabled())
}

describe('PDF batch dialog integration', () => {
  it('keeps directory relative paths for display only and submits each PDF with its own default title', async () => {
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json(accepted(`job-${payloads.length}`))
    }))
    const user = userEvent.setup()
    const onImported = vi.fn()
    const onClose = vi.fn()
    render(<NewImportDialog open onImported={onImported} onClose={onClose} />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    const first = file('same.pdf')
    const second = file('same.pdf')
    Object.defineProperty(first, 'webkitRelativePath', { value: 'folder/A/same.pdf' })
    Object.defineProperty(second, 'webkitRelativePath', { value: 'folder/B/same.pdf' })
    fireEvent.change(screen.getByLabelText('选择文件夹'), { target: { files: [first, new File(['x'], 'notes.txt'), second] } })
    expect(screen.getByText('folder/A/same.pdf')).toBeVisible()
    expect(screen.getByText('folder/B/same.pdf')).toBeVisible()
    expect(screen.getByText(/已略过 1 个非 PDF 文件/)).toBeVisible()
    await waitFor(() => expect(screen.getByRole('button', { name: '开始导入' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(onImported).toHaveBeenCalledTimes(1))
    expect(payloads).toHaveLength(2)
    for (const body of payloads) {
      expect(body).not.toContain('folder/')
      expect(body).not.toContain('name="paper_title"')
      expect(body).toContain('name="recognition_mode"\r\n\r\nmineru')
      expect(body).toContain('name="source_edition"\r\n\r\nannotated')
    }
    expect(onImported).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'pdf-batch', totalCount: 2, successCount: 2, failedCount: 0 }))
    expect(onClose).not.toHaveBeenCalled()
    expect(within(screen.getByRole('region', { name: '已选 PDF 清单' })).getAllByText(/已新建任务/)).toHaveLength(2)
  })

  it('retains successful and duplicate rows, retries just the failed file, and refreshes once per run', async () => {
    const requests: number[] = []
    // 此层验证接口/回调次数与 UI 汇总；重试的精确 File 身份由 hook 测试覆盖，
    // 不依赖 jsdom 的 multipart File 序列化（会把文件名转为 blob）。
    server.use(http.post(`${BASE}/imports/file`, () => {
      const attempt = requests.push(requests.length + 1)
      if (attempt === 2) return HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: '暂时失败' } }, { status: 500 })
      return HttpResponse.json(accepted(`job-${attempt}`, attempt === 3))
    }))
    const user = userEvent.setup()
    const onImported = vi.fn()
    const onClose = vi.fn()
    render(<NewImportDialog open onImported={onImported} onClose={onClose} />)
    await selectPdf(user, ['one.pdf', 'two.pdf', 'three.pdf'].map(file))
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(onImported).toHaveBeenCalledTimes(1))
    expect(onImported).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'pdf-batch', successCount: 1, duplicateCount: 1, failedCount: 1 }))
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('radio', { name: /学生版无答案/ })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: /重试失败文件/ }))
    await waitFor(() => expect(onImported).toHaveBeenCalledTimes(2))
    expect(requests).toEqual([1, 2, 3, 4])
    expect(onImported).toHaveBeenLastCalledWith(expect.objectContaining({ successCount: 2, duplicateCount: 1, failedCount: 0 }))
  })

  it('preserves the single-file callback and closes only after successful refresh', async () => {
    let posts = 0
    server.use(http.post(`${BASE}/imports/file`, () => { posts += 1; return HttpResponse.json(accepted('one')) }))
    const user = userEvent.setup()
    const onClose = vi.fn()
    const onImported = vi.fn().mockRejectedValueOnce(new Error('refresh unavailable')).mockResolvedValue(undefined)
    render(<NewImportDialog open onClose={onClose} onImported={onImported} />)
    await selectPdf(user, [file('one.pdf')])
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    expect(await screen.findByText(/列表刷新失败/)).toBeVisible()
    expect(onImported).toHaveBeenLastCalledWith({ kind: 'pdf', result: accepted('one') })
    expect(onClose).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: /刷新列表/ }))
    await waitFor(() => expect(onImported).toHaveBeenCalledTimes(2))
    expect(posts).toBe(1)
  })

  it('closing mid-upload stops later files and reopening never auto-resubmits', async () => {
    let posts = 0
    const abort = vi.spyOn(AbortController.prototype, 'abort')
    let finish: () => void = () => undefined
    const pending = new Promise<void>((resolve) => { finish = resolve })
    server.use(http.post(`${BASE}/imports/file`, async () => {
      posts += 1
      await pending
      return HttpResponse.json(accepted('late'))
    }))
    const user = userEvent.setup()
    const onImported = vi.fn()
    const onClose = vi.fn()
    const view = render(<NewImportDialog open onClose={onClose} onImported={onImported} />)
    await selectPdf(user, [file('one.pdf'), file('two.pdf')])
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(posts).toBe(1))
    await user.click(screen.getByRole('button', { name: '关闭' }))
    expect(onClose).toHaveBeenCalledOnce()
    expect(abort).toHaveBeenCalled()
    abort.mockRestore()
    view.rerender(<NewImportDialog open={false} onClose={onClose} onImported={onImported} />)
    view.rerender(<NewImportDialog open onClose={onClose} onImported={onImported} />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    finish()
    await waitFor(() => expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled())
    expect(posts).toBe(1)
    expect(onImported).not.toHaveBeenCalled()
    expect(screen.queryByText('one.pdf')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
  })
})
