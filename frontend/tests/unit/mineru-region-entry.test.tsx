// 模块职责：前端自动化测试（frontend/tests/unit/mineru-region-entry.test.tsx）。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { NewImportDialog } from '@/features/imports/NewImportDialog'
import { ReprocessDialog } from '@/features/imports/ReprocessDialog'
import { server } from '../msw/server'
import { pdfUploadLimits } from '../msw/handlers'

const BASE = 'http://localhost:3000/api/v1'
const options = {
  pdf_upload_limits: pdfUploadLimits,
  layout: { available: true, reason: null, model_name: 'layout', shared: false },
  modes: [
    { value: 'mineru_llm', label: 'MinerU + LLM', available: true, reason: null, model_name: 'text', shared: false },
    { value: 'vision_llm', label: '视觉 LLM', available: true, reason: null, model_name: 'vision', shared: false },
  ],
  default_mode: 'mineru_llm',
  mineru_region: {
    pipeline_version: 'mineru-region-v1', recognition_mode: 'mineru_llm', reuse_policy: 'whole-mineru-reuse-v1', review_policy: 'two-human-gates-v1',
    enabled: true, configured: true, available: true, reason: null,
  },
  zjw_mineru_region: { pipeline_version: 'mineru-region-v1', recognition_mode: 'vision_llm', review_policy: 'two-human-gates-v1', enabled: true, configured: true, available: true, reason: null },
}
const job = {
  id: 'parent', batch_id: 'batch', paper_id: 'paper', paper_title: '测试试卷', source: 'local',
  status: 'succeeded', stage: null, progress: 1, error_code: null, created_at: '2026-09-25T00:00:00Z',
  started_at: null, finished_at: null, retry_count: 0, cancel_requested: false, stage_states: {},
}
function serveOptions(mineru: Omit<typeof options.mineru_region, 'reason'> & { reason: string | null } = options.mineru_region) {
  server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({ ...options, mineru_region: mineru, zjw_mineru_region: { ...options.zjw_mineru_region, enabled: mineru.enabled, available: mineru.available, reason: mineru.reason } })))
}

describe('新版整卷 MinerU 入口', () => {
  it.each([
    { enabled: false, available: true },
    { enabled: true, available: false },
    { enabled: false, available: false },
  ])('enabled=$enabled available=$available 时禁用新版并保留旧流程默认', async ({ enabled, available }) => {
    serveOptions({ ...options.mineru_region, enabled, available, reason: '新版入口尚未开放' })
    render(<NewImportDialog open />)
    expect(await screen.findByText('新版入口尚未开放')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeDisabled()
    expect(screen.getByRole('radio', { name: /旧流程（默认）/ })).toBeChecked()
    expect(screen.getByRole('radio', { name: /MinerU \+ LLM/ })).toBeChecked()
  })

  it('接口缺少新版选项时不假装开关已开启', async () => {
    server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({ ...options, mineru_region: undefined, zjw_mineru_region: undefined })))
    render(<NewImportDialog open />)
    await screen.findByRole('radio', { name: /MinerU \+ LLM/ })
    expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeDisabled()
    expect(screen.getByRole('radio', { name: /旧流程（默认）/ })).toBeChecked()
  })

  it('即使新版可用也默认旧流程，旧组卷网请求省略 pipeline_version', async () => {
    serveOptions()
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json({ batch_id: 'batch', status: 'pending' })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await screen.findByRole('radio', { name: /MinerU \+ LLM/ })
    expect(screen.getByRole('radio', { name: /旧流程（默认）/ })).toBeChecked()
    await user.type(screen.getByLabelText('组卷网链接'), 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html')
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toEqual([{
      urls: ['https://zujuan.xkw.com/gzsx/shijuan/123p1.html'], subject: 'math', auto_paginate: true,
      recognition_mode: 'mineru_llm',
      source_edition: 'annotated',
    }]))
  })

  it('新版组卷网 JSON 发送固定视觉识别模式与流水线版本', async () => {
    serveOptions()
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json({ batch_id: 'batch', status: 'pending' })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await waitFor(() => expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeEnabled())
    await user.click(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
    expect(screen.getByText(/整卷 MinerU → 裁剪确认 → 视觉精识别 → 题目审核/)).toBeInTheDocument()
    expect(screen.getByText(/有异常的题目仍进入人工审核/)).toBeInTheDocument()
    await user.type(screen.getByLabelText('组卷网链接'), 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html')
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toEqual([{
      urls: ['https://zujuan.xkw.com/gzsx/shijuan/123p1.html'], subject: 'math', auto_paginate: true,
      recognition_mode: 'vision_llm', pipeline_version: 'mineru-region-v1', review_mode: 'manual', source_edition: 'annotated',
    }]))
  })

  it('新版组卷网固定人工审核，重开和切换入口不会出现自动审核', async () => {
    serveOptions()
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json({ batch_id: 'batch', status: 'pending' })
    }))
    const user = userEvent.setup()
    const view = render(<NewImportDialog open onClose={vi.fn()} />)
    await user.click(await screen.findByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
    expect(screen.getByText('必须人工审核')).toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /规则自动审核/ })).not.toBeInTheDocument()
    await user.type(screen.getByLabelText('组卷网链接'), 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html')
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toHaveLength(1))
    expect(payloads[0]).toMatchObject({ pipeline_version: 'mineru-region-v1', review_mode: 'manual' })
    expect(localStorage.getItem('review_mode')).toBeNull()
    view.rerender(<NewImportDialog open={false} onClose={vi.fn()} />)
    view.rerender(<NewImportDialog open onClose={vi.fn()} />)
    await user.click(await screen.findByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
    expect(screen.getByText('必须人工审核')).toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /规则自动审核/ })).not.toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: /旧流程（默认）/ }))
    expect(screen.queryByRole('radio', { name: /规则自动审核/ })).not.toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
    expect(screen.getByText('必须人工审核')).toBeInTheDocument()
  })

  it('新版 PDF 固定人工审核通过 multipart 传递', async () => {
    serveOptions()
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await user.click(await screen.findByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    expect(screen.getByText('必须人工审核')).toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /规则自动审核/ })).not.toBeInTheDocument()
    await user.upload(screen.getByLabelText('选择 PDF 文件'), new File(['%PDF-test'], 'paper.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toHaveLength(1))
    expect(payloads[0]).toContain('name="pipeline_version"\r\n\r\nmineru-region-v1')
    expect(payloads[0]).toContain('name="review_mode"\r\n\r\nmanual')
    expect(payloads[0]).toContain('name="source_edition"\r\n\r\nannotated')
  })

  it('新版本地 multipart 发送固定视觉识别模式与流水线版本', async () => {
    serveOptions()
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      expect(request.headers.get('content-type')).toMatch(/^multipart\/form-data; boundary=/)
      // 直接核对 multipart 字节，避免 Node 24 与 jsdom File 的跨 realm formData 解析差异。
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await waitFor(() => expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeEnabled())
    await user.click(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.upload(screen.getByLabelText('选择 PDF 文件'), new File(['%PDF-test'], 'paper.pdf', { type: 'application/pdf' }))
    await user.type(screen.getByLabelText('试卷标题（可选）'), '新版试卷')
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toHaveLength(1))
    expect(payloads[0]).toContain('name="recognition_mode"\r\n\r\nmineru_llm')
    expect(payloads[0]).toContain('name="pipeline_version"\r\n\r\nmineru-region-v1')
    expect(payloads[0]).toContain('name="review_mode"\r\n\r\nmanual')
    expect(payloads[0]).toContain('name="source_edition"\r\n\r\nannotated')
    expect(payloads[0]).toContain('name="paper_title"\r\n\r\n新版试卷')
    expect(payloads[0]).toContain('name="file"; filename=')
  })

  it('重新处理默认沿用原配置，显式新版不隐式改变参数来源', async () => {
    serveOptions()
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/parent/reprocess`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json({ ...job, id: 'child' })
    }))
    const user = userEvent.setup()
    const view = render(<ReprocessDialog jobId="parent" mode="reparse" onClose={vi.fn()} onSubmitted={vi.fn()} />)
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(payloads).toEqual([{ mode: 'reparse', configuration_mode: 'inherit' }]))
    view.unmount()
    render(<ReprocessDialog jobId="parent" mode="reparse" onClose={vi.fn()} onSubmitted={vi.fn()} />)
    await waitFor(() => expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeEnabled())
    await user.click(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(payloads[1]).toEqual({ mode: 'reparse', configuration_mode: 'inherit', recognition_mode: 'mineru_llm', pipeline_version: 'mineru-region-v1' }))
  })

  it('导入中心的实际重新解析按钮接到新版选择，而非旧的直接请求', async () => {
    serveOptions()
    const payloads: unknown[] = []
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [job], page: 1, page_size: 20, total: 1 })),
      http.get(`${BASE}/imports/parent`, () => HttpResponse.json(job)),
      http.get(`${BASE}/imports/parent/execution-config`, () => HttpResponse.json({ schema: 'execution-config-v1', complete: false, source: 'legacy', values: [{ key: 'layout.timeout_seconds', label: '定位单次超时', value: '120 秒', source: '历史任务快照' }], warnings: ['原审核配置未记录'] })),
      http.post(`${BASE}/imports/parent/reprocess`, async ({ request }) => {
        payloads.push(await request.json())
        return HttpResponse.json({ ...job, id: 'child' })
      }),
    )
    const user = userEvent.setup()
    render(<ImportCenter />)
    await user.click(await screen.findByRole('button', { name: /测试试卷/ }))
    await user.click(await screen.findByRole('button', { name: '实际执行配置' }))
    expect(await screen.findByText('120 秒')).toBeVisible()
    expect(screen.getByText('原审核配置未记录')).toBeVisible()
    await user.click(await screen.findByRole('button', { name: '重新解析' }))
    await waitFor(() => expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeEnabled())
    await user.click(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(payloads).toEqual([{ mode: 'reparse', configuration_mode: 'inherit', recognition_mode: 'mineru_llm', pipeline_version: 'mineru-region-v1' }]))
    expect(await screen.findByText('已创建重新解析任务。')).toBeInTheDocument()
  })

  it('新版任务进入识别后仍能从导入中心打开只读裁剪清单并明确重开', async () => {
    const recognizing = { ...job, pipeline_version: 'mineru-region-v1', status: 'running', stage: 'extracting_questions' }
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [recognizing], page: 1, page_size: 20, total: 1 })),
      http.get(`${BASE}/imports/parent`, () => HttpResponse.json(recognizing)),
    )
    const user = userEvent.setup()
    render(<ImportCenter />)
    await user.click(await screen.findByRole('button', { name: /测试试卷/ }))
    expect(await screen.findByRole('link', { name: '查看裁剪清单 / 重开' })).toHaveAttribute('href', '/imports/crop-review?job=parent')
  })
})

it('关闭创建弹窗再打开时立即默认旧流程，不沿用缓存的新流程选择或开关', async () => {
  serveOptions()
  const user = userEvent.setup()
  const view = render(<NewImportDialog open onClose={vi.fn()} />)
  await waitFor(() => expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeEnabled())
  await user.click(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
  await user.click(screen.getByRole('button', { name: '关闭' }))
  view.rerender(<NewImportDialog open={false} onClose={vi.fn()} />)
  view.rerender(<NewImportDialog open onClose={vi.fn()} />)
  expect(screen.getByRole('radio', { name: /旧流程（默认）/ })).toBeChecked()
  expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeDisabled()
})

it('PDF复用路线仅需文本绑定，视觉不可用也能显式选择，且没有自动批准文案', async () => {
  server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({ ...options, modes: options.modes.map(m => m.value === 'vision_llm' ? { ...m, available: false } : m) })))
  const user = userEvent.setup()
  render(<NewImportDialog open />)
  await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
  const route = await screen.findByRole('radio', { name: /新版整卷 MinerU 双审核/ })
  await waitFor(() => expect(route).toBeEnabled())
  await user.click(route)
  expect(screen.getByText(/整卷结果复用与文本结构化/)).toBeInTheDocument()
  expect(screen.getByText(/无法可靠复用的题自动单题 MinerU 重解析一次/)).toBeInTheDocument()
  expect(screen.queryByText(/新建导入可选择人工或规则自动审核/)).not.toBeInTheDocument()
})
