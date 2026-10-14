// 模块职责：前端自动化测试（frontend/tests/unit/mineru-region-entry.test.tsx）。
// 2026-10-13 旧定位执行退役：新建导入只走当前整卷 MinerU v4，重新处理须显式选择，
// 旧 region-v1 父任务不能沿用，历史读取与公共回归不在此文件覆盖。

import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { NewImportDialog } from '@/features/imports/NewImportDialog'
import { ReprocessDialog } from '@/features/imports/ReprocessDialog'
import { server } from '../msw/server'
import { mineruRegionOption, pdfUploadLimits, zjwMineruRegionOption, zjwQuestionOption } from '../msw/handlers'

const BASE = 'http://localhost:3000/api/v1'
const ZJW_DETAIL = 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html'
const ROUTE_HEADING = '导入流程 · 新版整卷 MinerU 双审核'
const RETIRED_PARENT = 'region-v1'

const options = {
  pdf_upload_limits: pdfUploadLimits,
  layout: { available: true, reason: null, model_name: 'layout', shared: false },
  modes: [
    { value: 'mineru_llm', label: 'MinerU + LLM', available: true, reason: null, model_name: 'text', shared: false },
    { value: 'vision_llm', label: '视觉 LLM', available: true, reason: null, model_name: 'vision', shared: false },
  ],
  default_mode: 'mineru_llm',
  mineru_region: mineruRegionOption,
  zjw_mineru_region: zjwMineruRegionOption,
  zjw_question: zjwQuestionOption,
}

const job = {
  id: 'parent', batch_id: 'batch', paper_id: 'paper', paper_title: '测试试卷', source: 'local',
  status: 'succeeded', stage: null, progress: 1, error_code: null, created_at: '2026-09-25T00:00:00Z',
  started_at: null, finished_at: null, retry_count: 0, cancel_requested: false, stage_states: {},
}

/** 覆盖当前 MinerU 配置夹具；传 undefined 的字段按“接口缺字段”处理（JSON 里不会出现）。 */
function serveOptions(patch: Record<string, unknown> = {}, extra: Record<string, unknown> = {}) {
  server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({
    ...options,
    ...extra,
    mineru_region: { ...options.mineru_region, ...patch },
    zjw_mineru_region: { ...options.zjw_mineru_region, ...patch },
  })))
}

function gate() {
  let resolve: () => void = () => undefined
  const promise = new Promise<void>((done) => { resolve = done })
  return { promise, resolve }
}

function recordPosts(path: string, payloads: unknown[]) {
  return http.post(`${BASE}${path}`, async ({ request }) => {
    payloads.push(await request.json())
    return HttpResponse.json({ ...job, id: 'child', batch_id: 'batch' })
  })
}
/** 把 multipart 请求体拆成字段表，避免把随机 boundary 当成契约比较。 */
function multipartFields(body: string) {
  const fields: Record<string, string> = {}
  const boundary = body.slice(0, body.indexOf('\r\n'))
  for (const part of body.split(boundary)) {
    const header = part.match(/name="([^"]+)"/)
    if (!header) continue
    fields[header[1]] = part.slice(part.indexOf('\r\n\r\n') + 4).replace(/\r\n$/, '')
  }
  return fields
}

async function choosePdfAndSubmit(user: ReturnType<typeof userEvent.setup>, name = 'paper.pdf') {
  await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
  await user.upload(screen.getByLabelText('选择 PDF 文件'), new File(['%PDF-test'], name, { type: 'application/pdf' }))
  await user.click(screen.getByRole('button', { name: '开始导入' }))
}

describe('新建导入的定位流程（旧协议已退役）', () => {
  it('新建 PDF 默认就是当前整卷 MinerU，不提供旧流程选择，首次提交直接带 v4 定位参数', async () => {
    serveOptions()
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    expect(await screen.findByText(ROUTE_HEADING)).toBeVisible()
    expect(screen.getByText(/定位只使用当前整卷 MinerU 流程；旧定位流程已退役，不提供选择/)).toBeVisible()
    expect(screen.queryByRole('radio', { name: /旧流程/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /新版整卷 MinerU 双审核/ })).not.toBeInTheDocument()
    expect(screen.queryByText('逐题识别路径')).not.toBeInTheDocument()
    expect(screen.queryByText(/规则自动审核/)).not.toBeInTheDocument()

    await choosePdfAndSubmit(user)
    await waitFor(() => expect(payloads).toHaveLength(1))
    expect(payloads[0]).toContain('name="recognition_mode"\r\n\r\nvision_llm')
    expect(payloads[0]).toContain('name="pipeline_version"\r\n\r\nmineru-region-v1')
    expect(payloads[0]).toContain('name="review_mode"\r\n\r\nmanual')
  })

  it('重置并重新打开后 payload 与初始提交完全一致', async () => {
    serveOptions()
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    const view = render(<NewImportDialog open onClose={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await screen.findByText(ROUTE_HEADING)
    await choosePdfAndSubmit(user)
    await waitFor(() => expect(payloads).toHaveLength(1))

    view.rerender(<NewImportDialog open={false} onClose={vi.fn()} />)
    view.rerender(<NewImportDialog open onClose={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await screen.findByText(ROUTE_HEADING)
    await choosePdfAndSubmit(user)
    await waitFor(() => expect(payloads).toHaveLength(2))
    expect(multipartFields(payloads[1])).toEqual(multipartFields(payloads[0]))
  })

  it('组卷网缺逐题入口时禁止提交，不自动回退已弃用整卷流程', async () => {
    serveOptions({}, { zjw_question: undefined })
    const payloads: unknown[] = []
    server.use(recordPosts('/imports/zjw-batches', payloads))
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    expect(await screen.findByRole('alert')).toHaveTextContent('整卷流程已弃用，不会自动回退')
    expect(screen.queryByText(ROUTE_HEADING)).not.toBeInTheDocument()
    await user.type(screen.getByLabelText('组卷网链接'), ZJW_DETAIL)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    expect(payloads).toHaveLength(0)
  })

  it('组卷网逐题入口不受退役影响，也不渲染整卷流程选择', async () => {
    serveOptions({}, {
      zjw_question: {
        pipeline_version: 'zjw-question-llm-v1', recognition_mode: 'vision_llm',
        available: true, reason: null, model_name: '视觉模型', cookie_available: true,
      },
    })
    const payloads: unknown[] = []
    server.use(recordPosts('/imports/zjw-batches', payloads))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    expect(await screen.findByText('来源逐题 · 视觉 LLM')).toBeVisible()
    expect(screen.queryByText(ROUTE_HEADING)).not.toBeInTheDocument()
    expect(screen.queryByText(/旧定位流程已退役/)).not.toBeInTheDocument()

    await user.type(screen.getByLabelText('组卷网链接'), ZJW_DETAIL)
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toEqual([{
      urls: [ZJW_DETAIL], subject: 'math', auto_paginate: true,
      recognition_mode: 'vision_llm', pipeline_version: 'zjw-question-llm-v1',
      review_mode: 'manual', source_edition: 'annotated',
    }]))
  })

  it.each([
    { case: '开关关闭', patch: { enabled: false } },
    { case: '后端判定不可用', patch: { available: false } },
    { case: '配置未就绪', patch: { configured: false } },
    { case: '缺少单路策略', patch: { recognition_strategy: undefined } },
    { case: '未知单路策略', patch: { recognition_strategy: 'unknown' } },
    { case: '历史复用不能冒充单路', patch: { reuse_policy: 'whole-mineru-reuse-v1' } },
    { case: '历史组装不能冒充单路', patch: { reuse_extraction_version: 'confirmed-block-fields-v2' } },
    { case: '审核策略不合规', patch: { review_policy: 'auto' } },
    { case: '识别模式与单路不匹配', patch: { recognition_mode: 'mineru_llm' } },
    { case: '缺整卷流程字段', patch: { pipeline_version: undefined } },
    { case: '已弃用流程', patch: { deprecated: true } },
  ])('新版整卷 MinerU 不可用（$case）时不提交，也不回退旧流程', async ({ patch }) => {
    serveOptions({ reason: '新版入口尚未开放', ...patch })
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    // PDF 新入口要求完整单路视觉配置；不可用时不回退历史流程。
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    expect(await screen.findByText(ROUTE_HEADING)).toBeVisible()
    expect(screen.getByRole('alert')).toHaveTextContent(/当前流程不可用，暂不能提交/)
    expect(screen.queryByRole('radio', { name: /旧流程/ })).not.toBeInTheDocument()

    await choosePdfAndSubmit(user)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    await waitFor(() => expect(payloads).toHaveLength(0))
  })

  it('缺省配置字段时按不可用处理并给出兜底原因', async () => {
    serveOptions({ enabled: undefined, available: undefined, configured: undefined, reason: undefined })
    render(<NewImportDialog open />)
    await userEvent.setup().click(screen.getByRole('button', { name: 'PDF 文件' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/新版入口尚未就绪或未提供可用配置。 当前流程不可用，暂不能提交/)
  })

  it('识别配置读取失败（503）时禁止提交，重新读取后恢复为 v4 默认', async () => {
    server.use(http.get(`${BASE}/imports/recognition-options`, () => new HttpResponse(null, { status: 503 })))
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    expect(await screen.findByRole('alert')).toHaveTextContent('读取导入流程配置失败，无法确认当前导入流程与容量，暂不能提交')
    expect(screen.queryByText(ROUTE_HEADING)).not.toBeInTheDocument()
    await choosePdfAndSubmit(user)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    expect(payloads).toHaveLength(0)

    serveOptions()
    await user.click(screen.getByRole('button', { name: '重新读取配置' }))
    expect(await screen.findByText(ROUTE_HEADING)).toBeVisible()
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toHaveLength(1))
    expect(payloads[0]).toContain('name="pipeline_version"\r\n\r\nmineru-region-v1')
  })

  it('配置读取中不误报不可用，读完后按可用渲染', async () => {
    const pending = gate()
    server.use(http.get(`${BASE}/imports/recognition-options`, async () => {
      await pending.promise
      return HttpResponse.json(options)
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    expect(screen.getByText('正在读取导入流程、识别模型和导入容量…')).toBeVisible()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText(ROUTE_HEADING)).not.toBeInTheDocument()
    await choosePdfAndSubmit(user)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()

    await act(async () => pending.resolve())
    expect(await screen.findByText(ROUTE_HEADING)).toBeVisible()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: '开始导入' })).toBeEnabled())
  })

  it('新 PDF 使用独立单路配置，不依赖旧 modes，仍要求最终人工审核', async () => {
    // modes 是历史逐题路径的可用性；新 PDF 只依据独立的新流程配置。
    serveOptions({}, {
      modes: options.modes.map((item) => ({ ...item, available: false, reason: '逐题识别模型未配置', model_name: null })),
      default_mode: null,
    })
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    await user.click(await screen.findByRole('button', { name: 'PDF 文件' }))
    expect(await screen.findByText(ROUTE_HEADING)).toBeVisible()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /新版整卷 MinerU 双审核/ })).not.toBeInTheDocument()
    expect(screen.queryByText('逐题识别路径')).not.toBeInTheDocument()
    expect(screen.getByText('必须人工审核')).toBeVisible()
    expect(screen.getByText(/单路视觉 LLM 识别/)).toBeVisible()
    expect(screen.getByText(/确认裁图后只调用视觉 LLM/)).toBeVisible()
    expect(screen.queryByText(/自动单题 MinerU 重解析/)).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: '审核方式' })).toHaveTextContent('确认后只用视觉 LLM')
    expect(screen.getByRole('region', { name: '审核方式' })).toHaveTextContent('不自动批准或发布')
    expect(screen.queryByText(/新建导入可选择人工或规则自动审核/)).not.toBeInTheDocument()
    expect(screen.queryByText(/规则自动审核/)).not.toBeInTheDocument()

    await user.upload(screen.getByLabelText('选择 PDF 文件'), new File(['%PDF-test'], 'paper.pdf', { type: 'application/pdf' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '开始导入' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toHaveLength(1))
    expect(payloads[0]).toContain('name="recognition_mode"\r\n\r\nvision_llm')
    expect(payloads[0]).toContain('name="pipeline_version"\r\n\r\nmineru-region-v1')
    expect(payloads[0]).toContain('name="review_mode"\r\n\r\nmanual')
  })
})

describe('重新处理的流程选择', () => {
  function serveReprocess(preview: Record<string, unknown> = {}, optionPatch: Record<string, unknown> = {}) {
    const previews: string[] = []
    serveOptions(optionPatch)
    server.use(
      http.get(`${BASE}/imports/parent/reprocess-config`, ({ request }) => {
        previews.push(new URL(request.url).searchParams.toString())
        return HttpResponse.json({
          original: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: [], warnings: [] },
          current: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: [], warnings: [] },
          can_inherit: true, inherit_reason: null, current_error: null,
          ...preview,
        })
      }),
    )
    return previews
  }

  it('旧 region-v1 父任务打开时不读预览、不提交，沿用父流程不可选', async () => {
    const previews = serveReprocess()
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline={RETIRED_PARENT} onClose={vi.fn()} onSubmitted={vi.fn()} />)

    expect(await screen.findByText(/父任务的旧定位流程已退役。请先在上方显式选择/)).toBeVisible()
    expect(screen.getByRole('radio', { name: /沿用父任务流程（旧定位流程已退役，不可用）/ })).toBeDisabled()
    expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeEnabled()
    expect(previews).toHaveLength(0)
    expect(screen.queryByText('正在读取重处理配置预览…')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(posts).toHaveLength(0)
    expect(previews).toHaveLength(0)
  })

  it('旧 region-v1 父任务显式选择新版后预览带 pipeline_version，仍须再选当前配置才提交 v4', async () => {
    // 真实后端对旧区域快照即便目标为 v4 也拒绝沿用原配置，只允许显式 current。
    const previews = serveReprocess({
      can_inherit: false,
      inherit_reason: '旧区域定位流程（region-v1）已退役，不能再执行定位；需要重新定位时请显式重新处理并选择当前 MinerU v4 流程',
    })
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline={RETIRED_PARENT} onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await screen.findByText(/父任务的旧定位流程已退役。请先在上方显式选择/)
    await user.click(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ }))
    await waitFor(() => expect(previews).toEqual(['mode=reparse&pipeline_version=mineru-region-v1']))
    expect(await screen.findByText(/旧区域定位流程（region-v1）已退役，不能再执行定位/)).toBeVisible()
    expect(screen.getByRole('radio', { name: '沿用原配置（默认）' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: '使用当前配置' })).not.toBeChecked()
    expect(screen.getByRole('button', { name: '确认重新解析' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(posts).toHaveLength(0)

    await user.click(screen.getByRole('radio', { name: '使用当前配置' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(posts).toEqual([{
      mode: 'reparse', configuration_mode: 'current', recognition_mode: 'vision_llm', pipeline_version: 'mineru-region-v1',
    }]))
  })

  it('v3 快照父任务（流水线仍是 mineru-region-v1）：预览拒绝沿用并给出协议退役原因，显式当前配置才能重新定位', async () => {
    // v3 与 v4 共用 mineru-region-v1 流水线标识；退役的是任务冻结的旧定位协议，不是父流程名。
    const previews = serveReprocess({
      can_inherit: false,
      inherit_reason: '任务冻结的旧定位协议已退役，不能再执行定位；需要重新定位时请显式重新处理并选择当前配置（current），采用当前 MinerU v4 流程',
    })
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline="mineru-region-v1" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    // 父流程未被识别为退役流程，打开即按 mode=reparse 读取预览，不要求先选流程。
    expect(await screen.findByText(/任务冻结的旧定位协议已退役/)).toBeVisible()
    expect(previews).toEqual(['mode=reparse'])
    expect(screen.queryByText(/父任务的旧定位流程已退役/)).not.toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /沿用父任务流程（默认，仅流程选择）/ })).toBeChecked()
    expect(screen.getByRole('radio', { name: '沿用原配置（默认）' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: '使用当前配置' })).not.toBeChecked()
    expect(screen.getByRole('button', { name: '确认重新解析' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(posts).toHaveLength(0)

    await user.click(screen.getByRole('radio', { name: '使用当前配置' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    // 沿用父流程（mineru-region-v1）时 payload 不额外声明识别模式或流水线。
    await waitFor(() => expect(posts).toEqual([{ mode: 'reparse', configuration_mode: 'current' }]))
  })

  it('v4 父任务沿用原配置可用，不隐式切换流程', async () => {
    const previews = serveReprocess()
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline="mineru-region-v1" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    expect(previews).toEqual(['mode=reparse'])
    expect(screen.getByRole('radio', { name: /沿用父任务流程（默认，仅流程选择）/ })).toBeChecked()
    expect(screen.getByRole('radio', { name: '沿用原配置（默认）' })).toBeChecked()

    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(posts).toEqual([{ mode: 'reparse', configuration_mode: 'inherit' }]))
  })

  it('旧 region-v1 父任务不能通过 Markdown 重新切题', async () => {
    const previews = serveReprocess()
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="resplit" parentPipeline={RETIRED_PARENT} onClose={vi.fn()} onSubmitted={vi.fn()} />)

    expect(await screen.findByRole('alert')).toHaveTextContent(/父任务的旧定位流程已退役，且区域流程不支持 Markdown 重新切题/)
    expect(screen.getByRole('button', { name: '确认重新切题' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新切题' }))
    expect(posts).toHaveLength(0)
    expect(previews.every((query) => !query.includes('pipeline_version'))).toBe(true)
  })

  it.each(['legacy_markdown', 'zjw-question-llm-v1'])('非定位父任务（%s）不受退役影响', async (pipeline) => {
    const previews = serveReprocess()
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline={pipeline} onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    expect(previews).toEqual(['mode=reparse'])
    expect(screen.getByRole('radio', { name: /沿用父任务流程（默认，仅流程选择）/ })).toBeChecked()
    expect(screen.queryByText(/旧定位流程已退役/)).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(posts).toEqual([{ mode: 'reparse', configuration_mode: 'inherit' }]))
  })

  it('新版整卷 MinerU 不可用时禁止重新定位，不改用旧流程', async () => {
    const previews = serveReprocess({}, { enabled: false, reason: '新版入口尚未开放' })
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline={RETIRED_PARENT} onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await screen.findByText(/父任务的旧定位流程已退役。请先在上方显式选择/)
    expect(await screen.findByText(/新版入口尚未开放 当前流程不可用时无法重新定位，不会改用旧流程/)).toBeVisible()
    expect(screen.getByRole('radio', { name: /新版整卷 MinerU 双审核/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: '确认重新解析' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(posts).toHaveLength(0)
    expect(previews).toHaveLength(0)
  })
})

describe('导入中心的重新处理入口', () => {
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
    await waitFor(() => expect(payloads).toEqual([{ mode: 'reparse', configuration_mode: 'inherit', recognition_mode: 'vision_llm', pipeline_version: 'mineru-region-v1' }]))
    expect(await screen.findByText('已创建重新解析任务。')).toBeInTheDocument()
  })

  it('深链进入且不在当前页的旧定位任务也能识别退役父流程', async () => {
    serveOptions()
    const retired = { ...job, id: 'import-9', pipeline_version: RETIRED_PARENT, paper_title: '旧定位历史任务' }
    const listJob = { ...job, id: 'parent', paper_title: '当前页任务' }
    const previews: string[] = []
    const posts: unknown[] = []
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [listJob], page: 1, page_size: 20, total: 1 })),
      http.get(`${BASE}/imports/:jobId`, ({ params }) => HttpResponse.json(params.jobId === 'import-9' ? retired : listJob)),
      http.get(`${BASE}/imports/import-9/reprocess-config`, ({ request }) => {
        previews.push(new URL(request.url).searchParams.toString())
        return HttpResponse.json({
          original: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: [], warnings: [] },
          current: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: [], warnings: [] },
          can_inherit: true, inherit_reason: null, current_error: null,
        })
      }),
      http.post(`${BASE}/imports/import-9/reprocess`, async ({ request }) => {
        posts.push(await request.json())
        return HttpResponse.json({ ...job, id: 'child' })
      }),
    )
    const user = userEvent.setup()
    render(<ImportCenter initialJobId="import-9" />)

    expect(await screen.findByRole('button', { name: '收起试卷 旧定位历史任务 的任务详情' })).toBeVisible()
    await waitFor(() => expect(screen.getByRole('button', { name: '重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '重新解析' }))
    expect(await screen.findByText(/父任务的旧定位流程已退役。请先在上方显式选择/)).toBeVisible()
    expect(screen.getByRole('radio', { name: /沿用父任务流程（旧定位流程已退役，不可用）/ })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(previews).toHaveLength(0)
    expect(posts).toHaveLength(0)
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
