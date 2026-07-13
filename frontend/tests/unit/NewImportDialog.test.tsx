import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { NewImportDialog } from '@/features/imports/NewImportDialog'
import { server } from '../msw/server'


const BASE = 'http://127.0.0.1:8000/api/v1'
const detailUrl = 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html'
const listUrl = 'https://zujuan.xkw.com/gzsx/shijuan/?grade=10'

beforeEach(() => localStorage.clear())

describe('NewImportDialog', () => {
  it('classifies mixed lines and enables automatic pagination by default', async () => {
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    await user.type(
      screen.getByLabelText('组卷网链接'),
      `${detailUrl}\n${listUrl}\n${detailUrl}\n错误文本`,
    )

    expect(screen.getByText('详情页 1')).toBeVisible()
    expect(screen.getByText('列表页 1')).toBeVisible()
    expect(screen.getByText('重复 1')).toBeVisible()
    expect(screen.getByText('无效 1')).toBeVisible()
    expect(screen.getByRole('checkbox', { name: '自动翻页' })).toBeChecked()
  })

  it('disables close and submit while uploading', async () => {
    server.use(
      http.post(`${BASE}/imports/file`, async () => {
        await delay(150)
        return HttpResponse.json({
          duplicate: false,
          batch_id: 'batch-1',
          paper_id: 'paper-1',
          job_id: 'job-1',
          paper_title: '试卷',
          job_status: 'queued',
          polling_url: '/api/v1/import-jobs/job-1',
        })
      }),
    )
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.upload(
      screen.getByLabelText('选择 PDF 文件'),
      new File(['%PDF-1.7'], '试卷.pdf', { type: 'application/pdf' }),
    )

    await user.click(screen.getByRole('button', { name: '开始导入' }))

    expect(screen.getByRole('button', { name: '提交中' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
    await waitFor(() => expect(screen.getByRole('button', { name: '开始导入' })).toBeEnabled())
  })

  it('rejects a non-PDF filename even when the browser reports a PDF MIME type', async () => {
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))

    await user.upload(
      screen.getByLabelText('选择 PDF 文件'),
      new File(['not-a-pdf'], '伪装文件.txt', { type: 'application/pdf' }),
      { applyAccept: false },
    )

    expect(screen.getByText('当前仅支持 PDF 文件。')).toBeVisible()
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
  })
})
