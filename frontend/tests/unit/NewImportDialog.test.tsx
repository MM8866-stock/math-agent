// 模块职责：前端自动化测试（frontend/tests/unit/NewImportDialog.test.tsx）。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { NewImportDialog } from '@/features/imports/NewImportDialog'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const detailUrl = 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html'
const listUrl = 'https://zujuan.xkw.com/gzsx/shijuan/?grade=10'

beforeEach(() => localStorage.clear())

describe('NewImportDialog', () => {
  it('only explains secondary review costs for annotated ZJW imports', async () => {
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    const notice = /AI 二审，可能产生额外费用/
    expect(await screen.findByText(notice)).toBeVisible()
    await user.click(screen.getByRole('radio', { name: /学生版无答案/ }))
    expect(screen.queryByText(notice)).toBeNull()
    await user.click(screen.getByRole('radio', { name: /解析版有答案/ }))
    expect(screen.getByText(notice)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    expect(screen.queryByText(notice)).toBeNull()
  })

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
    expect(screen.getByRole('checkbox', { name: '自动翻页直到没有下一页' })).toBeChecked()
    expect(screen.getByText(/不限制列表页数和新试卷数量/)).toBeVisible()
    expect(screen.queryByText(/最多扫描 2 个列表页、新建 3 张试卷/)).toBeNull()
  })

  it('submits the selected source edition and the source-matched new route for both PDF and URL imports', async () => {
    const submissions: Array<{ path: string; edition: unknown; recognition: unknown; pipeline: unknown; review: unknown }> = []
    server.use(
      http.post(`${BASE}/imports/file`, async ({ request }) => {
        const body = await request.text()
        const field = (name: string) => body.match(new RegExp(`name="${name}"\r?\n\r?\n([^\r\n]+)`))?.[1]
        submissions.push({
          path: 'file',
          edition: field('source_edition'),
          recognition: field('recognition_mode'),
          pipeline: field('pipeline_version'),
          review: field('review_mode'),
        })
        return HttpResponse.json({ job_id: 'job-1', paper_id: 'paper-1', batch_id: 'batch-1', job_status: 'queued' })
      }),
      http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
        const body = await request.json() as { source_edition?: string; recognition_mode?: string; pipeline_version?: string; review_mode?: string }
        submissions.push({ path: 'urls', edition: body.source_edition, recognition: body.recognition_mode, pipeline: body.pipeline_version, review: body.review_mode })
        return HttpResponse.json({ batch_id: 'batch-2', status: 'pending' })
      }),
    )
    const user = userEvent.setup()
    const { unmount } = render(<NewImportDialog open />)
    await user.click(screen.getByRole('radio', { name: /学生版无答案/ }))
    await user.type(screen.getByLabelText('组卷网链接'), detailUrl)
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    // 组卷网走逐题新流程，审核方式由前端固定为 automatic。
    await waitFor(() => expect(submissions).toEqual([
      { path: 'urls', edition: 'student', recognition: 'vision_llm', pipeline: 'zjw-question-llm-v1', review: 'automatic' },
    ]))
    unmount()

    render(<NewImportDialog open />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.click(screen.getByRole('radio', { name: /解析版有答案/ }))
    await user.upload(
      screen.getByLabelText('选择 PDF 文件'),
      new File(['%PDF-1.7'], '讲义.pdf', { type: 'application/pdf' }),
    )
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(submissions).toEqual([
      { path: 'urls', edition: 'student', recognition: 'vision_llm', pipeline: 'zjw-question-llm-v1', review: 'automatic' },
      { path: 'file', edition: 'annotated', recognition: 'mineru', pipeline: 'mineru-region-v1', review: 'automatic' },
    ]))
  })
  it('lets users cancel an in-flight PDF upload and retry', async () => {
    server.use(
      http.post(`${BASE}/imports/file`, async () => {
        await delay('infinite')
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
    const onImported = vi.fn()
    render(<NewImportDialog open onImported={onImported} />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.upload(
      screen.getByLabelText('选择 PDF 文件'),
      new File(['%PDF-1.7'], '试卷.pdf', { type: 'application/pdf' }),
    )

    await user.click(screen.getByRole('button', { name: '开始导入' }))

    expect(screen.getByRole('button', { name: '提交中' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '关闭' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: '取消上传' }))

    expect(await screen.findByText(/上传已取消；若服务端已接纳/)).toBeVisible()
    expect(screen.getByRole('button', { name: '关闭' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '重试失败文件' })).toBeEnabled()
    expect(onImported).not.toHaveBeenCalled()
  })

  it('rejects a non-PDF filename even when the browser reports a PDF MIME type', async () => {
    const user = userEvent.setup({ applyAccept: false })
    render(<NewImportDialog open />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))

    await user.upload(
      screen.getByLabelText('选择 PDF 文件'),
      new File(['not-a-pdf'], '伪装文件.txt', { type: 'application/pdf' }),
    )

    expect(screen.getByText('已略过 1 个非 PDF 文件，仅支持 PDF。')).toBeVisible()
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
  })

  it('explains that PDF imports require an active embedding model', async () => {
    server.use(
      http.post(`${BASE}/imports/file`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'MODEL_NOT_CONFIGURED',
              message: 'Active question embedding binding is required',
            },
          },
          { status: 422 },
        ),
      ),
    )
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.upload(
      screen.getByLabelText('选择 PDF 文件'),
      new File(['%PDF-1.7'], '试卷.pdf', { type: 'application/pdf' }),
    )

    await user.click(screen.getByRole('button', { name: '开始导入' }))

    expect(
      await screen.findByText('尚未配置题目向量模型，请先在模型设置中完成配置。'),
    ).toBeVisible()
  })

  it('clears the submitted URL after a successful import', async () => {
    server.use(
      http.post(`${BASE}/imports/zjw-batches`, () =>
        HttpResponse.json({
          batch_id: 'batch-1',
          status: 'pending',
          scanned_pages: 0,
          discovered: 0,
          new: 0,
          skipped: 0,
          restricted: 0,
          reason: null,
          cancel_requested: false,
          polling_url: '/api/v1/imports/batches/batch-1',
          dispatch_pending: false,
        }),
      ),
    )
    const user = userEvent.setup()
    const onClose = vi.fn()
    render(<NewImportDialog open onClose={onClose} />)

    await user.type(screen.getByLabelText('组卷网链接'), detailUrl)
    await user.click(screen.getByRole('button', { name: '开始导入' }))

    await waitFor(() => expect(onClose).toHaveBeenCalledOnce())
    expect(screen.getByLabelText('组卷网链接')).toHaveValue('')
  })
})
