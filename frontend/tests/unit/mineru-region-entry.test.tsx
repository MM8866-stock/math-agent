// 模块职责：前端自动化测试（frontend/tests/unit/mineru-region-entry.test.tsx）。
// 当前 PDF 使用规则字段组装＋独立 AI 图文审核，不依赖逐题主视觉模型；
// 组卷网保留逐题视觉识别。重新处理须按真实来源显式选择，不能静默升级。

import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { NewImportDialog } from '@/features/imports/NewImportDialog'
import { ReprocessDialog } from '@/features/imports/ReprocessDialog'
import { renderAsAdministrator } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'
import { mineruRegionOption, pdfUploadLimits, zjwMineruRegionOption, zjwQuestionOption } from '../msw/handlers'

const BASE = 'http://localhost:3000/api/v1'
const ZJW_DETAIL = 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html'
const ROUTE_HEADING = '导入流程'
const NEW_FLOW_PDF = '规则字段组装＋AI 图文审核（整卷 MinerU 定位）'
const NEW_FLOW_ZJW = '逐题视觉识别＋AI 图文审核（来源逐题图片）'
const RETIRED_PARENT = 'region-v1'

const options = {
  pdf_upload_limits: pdfUploadLimits,
  layout: { available: true, reason: null, model_name: 'layout', shared: false },
  modes: [
    { value: 'mineru_llm', label: 'MinerU + LLM', available: false, reason: '旧区域流程已退役', model_name: 'text', shared: false },
    { value: 'vision_llm', label: '视觉 LLM', available: false, reason: '旧区域流程已退役', model_name: 'vision', shared: false },
  ],
  default_mode: null,
  mineru_region: mineruRegionOption,
  // 旧整卷组卷网选项仍由后端返回，前端新入口不再读取它。
  zjw_mineru_region: zjwMineruRegionOption,
  zjw_question: zjwQuestionOption,
}

const job = {
  id: 'parent', batch_id: 'batch', paper_id: 'paper', paper_title: '测试试卷', source: 'local_upload',
  status: 'succeeded', stage: null, progress: 1, error_code: null, created_at: '2026-09-25T00:00:00Z',
  started_at: null, finished_at: null, retry_count: 0, cancel_requested: false, stage_states: {},
}

/** 覆盖当前识别配置夹具；传 undefined 的字段按「接口缺字段」处理（JSON 里不会出现）。 */
function serveOptions(patch: Record<string, unknown> = {}, extra: Record<string, unknown> = {}) {
  server.use(http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json({
    ...options,
    ...extra,
    mineru_region: { ...options.mineru_region, ...patch },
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

describe('新建导入的识别流程（主识别＋AI 异常审核）', () => {
  it('新建 PDF 默认就是主识别＋AI 异常审核，首次提交直接带新策略参数', async () => {
    serveOptions()
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    expect(await screen.findByRole('region', { name: ROUTE_HEADING })).toBeVisible()
    expect(screen.getByText('自动提取与图文核对，仅疑问需人工处理')).toBeVisible()
    const details = screen.getByText('流程与责任说明').closest('details')
    expect(details).not.toHaveAttribute('open')
    await user.click(screen.getByText('流程与责任说明'))
    expect(screen.getByText(/不调用逐题字段识别 LLM/)).toBeVisible()
    expect(screen.getByText(/正常题目自动通过，仅疑问进入人工队列/)).toBeVisible()
    expect(screen.queryByRole('radio', { name: /旧流程/ })).not.toBeInTheDocument()
    expect(screen.queryByText(/双审核/)).not.toBeInTheDocument()
    expect(screen.queryByText(/规则自动审核/)).not.toBeInTheDocument()

    await choosePdfAndSubmit(user)
    await waitFor(() => expect(payloads).toHaveLength(1))
    expect(payloads[0]).toContain('name="recognition_mode"\r\n\r\nmineru')
    expect(payloads[0]).toContain('name="pipeline_version"\r\n\r\nmineru-region-v1')
    expect(payloads[0]).toContain('name="review_mode"\r\n\r\nautomatic')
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
    await choosePdfAndSubmit(user)
    await waitFor(() => expect(payloads).toHaveLength(1))

    view.rerender(<NewImportDialog open={false} onClose={vi.fn()} />)
    view.rerender(<NewImportDialog open onClose={vi.fn()} />)
    await choosePdfAndSubmit(user)
    await waitFor(() => expect(payloads).toHaveLength(2))
    expect(multipartFields(payloads[1])).toEqual(multipartFields(payloads[0]))
  })

  it('组卷网入口固定走逐题新流程，提交自动审核且不生成整卷流程选择', async () => {
    serveOptions()
    const payloads: unknown[] = []
    server.use(recordPosts('/imports/zjw-batches', payloads))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    expect(await screen.findByRole('region', { name: '组卷网逐题识别' })).toBeVisible()
    await user.click(screen.getByText('流程与责任说明'))
    expect(screen.getByText(/只将已封存的答案与解析原图发送给 MinerU 定位配图/)).toBeVisible()
    expect(screen.queryByText(/不使用 MinerU/)).not.toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: /学生版无答案/ }))
    expect(screen.getByText(/不使用 MinerU、裁剪或规则字段组装/)).toBeVisible()
    expect(screen.queryByText(/发送给 MinerU/)).not.toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: /解析版有答案/ }))
    expect(screen.queryByRole('region', { name: ROUTE_HEADING })).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /视觉 LLM$/ })).not.toBeInTheDocument()

    await user.type(screen.getByLabelText('组卷网链接'), ZJW_DETAIL)
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toEqual([{
      urls: [ZJW_DETAIL], subject: 'math', auto_paginate: true, metadata_course_scope: null,
      recognition_mode: 'vision_llm', pipeline_version: 'zjw-question-llm-v1',
      review_mode: 'automatic', source_edition: 'annotated',
    }]))
  })

  it('组卷网缺逐题配置时禁止提交，绝不退回整卷 MinerU 路径', async () => {
    serveOptions({}, { zjw_question: undefined })
    const payloads: unknown[] = []
    server.use(recordPosts('/imports/zjw-batches', payloads))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    await screen.findByRole('region', { name: '组卷网逐题识别' })
    expect(screen.getByText(/逐题流程、主识别模型或独立审核模型尚未就绪/)).toHaveAttribute('role', 'alert')
    expect(screen.getByText(/整卷流程已弃用，不会自动回退/)).toBeVisible()
    await user.type(screen.getByLabelText('组卷网链接'), ZJW_DETAIL)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    expect(screen.queryByRole('region', { name: ROUTE_HEADING })).not.toBeInTheDocument()
    expect(payloads).toHaveLength(0)
  })

  it.each([
    { case: '开关关闭', patch: { enabled: false } },
    { case: '后端判定不可用', patch: { available: false } },
    { case: '配置未就绪', patch: { configured: false } },
    { case: '缺策略标记', patch: { recognition_strategy: undefined } },
    { case: '策略标记为旧值', patch: { recognition_strategy: 'single-vision-v1' } },
    { case: '未知策略标记', patch: { recognition_strategy: 'unknown' } },
    { case: '审核策略为旧双人工门禁', patch: { review_policy: 'two-human-gates-v1' } },
    { case: '审核策略不合规', patch: { review_policy: 'auto' } },
    { case: '审核方式不是自动', patch: { review_mode: 'manual' } },
    { case: '缺独立审核模型名', patch: { review_model_name: undefined } },
    { case: '审核模型名为空白', patch: { review_model_name: '  ' } },
    { case: '识别模式不是视觉', patch: { recognition_mode: 'mineru_llm' } },
    { case: '缺整卷流程字段', patch: { pipeline_version: undefined } },
    { case: '已弃用流程', patch: { deprecated: true } },
  ])('新流程不可用（$case）时不提交，也不回退旧流程', async ({ patch }) => {
    serveOptions({ reason: '当前流程尚未就绪', ...patch })
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    expect(await screen.findByRole('region', { name: ROUTE_HEADING })).toBeVisible()
    expect(screen.getByRole('alert')).toHaveTextContent(/暂不能提交，不会回退旧流程或改用其他审核模型/)
    expect(screen.queryByRole('radio', { name: /旧流程/ })).not.toBeInTheDocument()

    await choosePdfAndSubmit(user)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    await waitFor(() => expect(payloads).toHaveLength(0))
  })

  it('缺省配置字段时按不可用处理并给出兜底原因', async () => {
    serveOptions({ enabled: undefined, available: undefined, configured: undefined, reason: undefined, model_name: undefined, review_model_name: undefined })
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/当前规则组装流程或独立审核模型尚未就绪。 暂不能提交/)
  })

  it('识别配置读取失败（503）时禁止提交，重新读取后恢复为新流程默认', async () => {
    server.use(http.get(`${BASE}/imports/recognition-options`, () => new HttpResponse(null, { status: 503 })))
    const payloads: string[] = []
    server.use(http.post(`${BASE}/imports/file`, async ({ request }) => {
      payloads.push(await request.text())
      return HttpResponse.json({ job_id: 'child', duplicate: false })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    expect(await screen.findByRole('alert')).toHaveTextContent('读取导入流程配置失败，无法确认当前导入流程与容量，暂不能提交')
    expect(screen.queryByRole('region', { name: ROUTE_HEADING })).not.toBeInTheDocument()
    await choosePdfAndSubmit(user)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
    expect(payloads).toHaveLength(0)

    serveOptions()
    await user.click(screen.getByRole('button', { name: '重新读取配置' }))
    expect(await screen.findByRole('region', { name: ROUTE_HEADING })).toBeVisible()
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
    expect(screen.queryByRole('region', { name: ROUTE_HEADING })).not.toBeInTheDocument()
    await choosePdfAndSubmit(user)
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()

    await act(async () => pending.resolve())
    expect(await screen.findByRole('region', { name: ROUTE_HEADING })).toBeVisible()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: '开始导入' })).toBeEnabled())
  })

  it('新 PDF 使用独立新流程配置，不依赖旧 modes，审核与来源说明准确', async () => {
    // modes 是历史逐题路径的可用性；新 PDF 只依据独立的新流程配置，全部不可用也不影响。
    serveOptions({ model_name: null }, {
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
    expect(await screen.findByRole('region', { name: ROUTE_HEADING })).toBeVisible()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText('逐题识别路径')).not.toBeInTheDocument()
    await user.click(screen.getByText('流程与责任说明'))
    expect(screen.getByText(/异常裁剪保留人工处理/)).toBeVisible()
    expect(screen.getByText(/不生成答案或解析/)).toBeVisible()
    expect(screen.getByText(/自动审核不保证绝对正确，发布仍遵守已有门禁/)).toBeVisible()
    expect(screen.queryByText(/主识别模型：/)).not.toBeInTheDocument()
    expect(screen.getByText('审核模型：review')).toBeVisible()
    expect(screen.queryByText(/必须人工审核/)).not.toBeInTheDocument()
    expect(screen.queryByText(/规则自动审核/)).not.toBeInTheDocument()
    expect(screen.queryByText(/AI 补全会标注来源/)).not.toBeInTheDocument()

    await user.upload(screen.getByLabelText('选择 PDF 文件'), new File(['%PDF-test'], 'paper.pdf', { type: 'application/pdf' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '开始导入' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(payloads).toHaveLength(1))
    expect(payloads[0]).toContain('name="recognition_mode"\r\n\r\nmineru')
    expect(payloads[0]).toContain('name="pipeline_version"\r\n\r\nmineru-region-v1')
    expect(payloads[0]).toContain('name="review_mode"\r\n\r\nautomatic')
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
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline={RETIRED_PARENT} parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    expect(await screen.findByText(/父任务的旧定位流程已退役。请先在上方显式选择/)).toBeVisible()
    expect(screen.getByRole('radio', { name: /沿用父任务流程（旧定位流程已退役，不可用）/ })).toBeDisabled()
    expect(screen.getByRole('radio', { name: NEW_FLOW_PDF })).toBeEnabled()
    expect(previews).toHaveLength(0)
    expect(screen.queryByText('正在读取重处理配置预览…')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(posts).toHaveLength(0)
    expect(previews).toHaveLength(0)
  })

  it('local_upload 父任务显式选择新流程后预览带 pipeline_version，仍须再选当前配置才提交', async () => {
    // 真实后端对旧区域快照即便目标为 v4 也拒绝沿用原配置，只允许显式 current。
    const previews = serveReprocess({
      can_inherit: false,
      inherit_reason: '旧区域定位流程（region-v1）已退役，不能再执行定位；需要重新定位时请显式重新处理并选择当前流程',
    })
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline={RETIRED_PARENT} parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await screen.findByText(/父任务的旧定位流程已退役。请先在上方显式选择/)
    await user.click(screen.getByRole('radio', { name: NEW_FLOW_PDF }))
    await waitFor(() => expect(previews).toEqual(['mode=reparse&pipeline_version=mineru-region-v1']))
    // 已显式选择新流程时优先说明必须另选当前配置，不再重复父流程的沿用失败原因。
    expect(await screen.findByText(/已显式选择新流程，必须另选「使用当前配置」/)).toBeVisible()
    expect(screen.getByRole('radio', { name: '沿用原配置（默认）' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: '使用当前配置' })).not.toBeChecked()
    expect(screen.getByRole('button', { name: '确认重新解析' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(posts).toHaveLength(0)

    await user.click(screen.getByRole('radio', { name: '使用当前配置' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(posts).toEqual([{
      mode: 'reparse', configuration_mode: 'current', recognition_mode: 'mineru', pipeline_version: 'mineru-region-v1',
    }]))
  })

  it('zjw 父任务按真实来源选逐题新流程，提交 zjw-question-llm-v1 而不是整卷流程', async () => {
    const previews = serveReprocess()
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline="legacy_markdown" parentSource="zjw" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    expect(screen.getByRole('radio', { name: NEW_FLOW_ZJW })).toBeEnabled()
    expect(screen.queryByRole('radio', { name: NEW_FLOW_PDF })).not.toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: NEW_FLOW_ZJW }))
    await waitFor(() => expect(previews).toEqual(['mode=reparse', 'mode=reparse&pipeline_version=zjw-question-llm-v1']))
    await user.click(screen.getByRole('radio', { name: '使用当前配置' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(posts).toEqual([{
      mode: 'reparse', configuration_mode: 'current', recognition_mode: 'vision_llm', pipeline_version: 'zjw-question-llm-v1',
    }]))
  })

  it('未确认来源时不提供新流程选项，也不按猜测的流程提交', async () => {
    const previews = serveReprocess()
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline="legacy_markdown" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    expect(await screen.findByText(/未确认来源，暂不提供新流程选项/)).toBeVisible()
    expect(screen.queryByRole('radio', { name: NEW_FLOW_PDF })).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: NEW_FLOW_ZJW })).not.toBeInTheDocument()
    expect(previews).toEqual(['mode=reparse'])
  })

  it('v3 快照父任务（流水线仍是 mineru-region-v1）：预览拒绝沿用并给出协议退役原因，显式当前配置才能重新定位', async () => {
    // v3 与 v4 共用 mineru-region-v1 流水线标识；退役的是任务冻结的旧定位协议，不是父流程名。
    const previews = serveReprocess({
      can_inherit: false,
      inherit_reason: '任务冻结的旧定位协议已退役，不能再执行定位；需要重新定位时请显式重新处理并选择当前配置（current）',
    })
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline="mineru-region-v1" parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    // 父流程未被识别为退役流程，打开即按 mode=reparse 读取预览，不要求先选流程。
    expect(await screen.findByText(/任务冻结的旧定位协议已退役/)).toBeVisible()
    expect(previews).toEqual(['mode=reparse'])
    expect(screen.queryByText(/父任务的旧定位流程已退役/)).not.toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /沿用父任务流程（默认，仅流程选择）/ })).toBeChecked()
    expect(screen.getByRole('radio', { name: '沿用原配置（默认）' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '确认重新解析' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(posts).toHaveLength(0)

    await user.click(screen.getByRole('radio', { name: '使用当前配置' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    // 沿用父流程（mineru-region-v1）时 payload 不额外声明识别模式或流水线。
    await waitFor(() => expect(posts).toEqual([{ mode: 'reparse', configuration_mode: 'current' }]))
  })

  it('同 pipeline 但当前配置会把旧策略换为新策略时必须显式选新流程，不能声称沿用父流程', async () => {
    // 旧任务与新任务共用 mineru-region-v1；只看流程名会误判为「沿用」，这里必须由策略值判定。
    const legacyValues = [
      { key: 'recognition_strategy', label: 'recognition_strategy', value: 'single-vision-v1', source: 'recorded' },
      { key: 'review_policy', label: 'review_policy', value: 'two-human-gates-v1', source: 'recorded' },
    ]
    const newValues = [
      { key: 'recognition_strategy', label: 'recognition_strategy', value: 'primary-with-ai-review-v1', source: 'recorded' },
      { key: 'review_policy', label: 'review_policy', value: 'ai-exception-review-v1', source: 'recorded' },
    ]
    const posts: unknown[] = []
    serveOptions()
    server.use(
      http.get(`${BASE}/imports/parent/reprocess-config`, () => HttpResponse.json({
        original: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: legacyValues, warnings: [] },
        current: { schema: 'execution-config-v1', complete: true, source: 'recorded', values: newValues, warnings: [] },
        can_inherit: true, inherit_reason: null, current_error: null,
      })),
      recordPosts('/imports/parent/reprocess', posts),
    )
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline="mineru-region-v1" parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('radio', { name: '使用当前配置' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/当前配置会将原策略改为逐题视觉识别＋AI 图文审核/)
    expect(screen.getByRole('button', { name: '确认重新解析' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(posts).toHaveLength(0)

    // 改回沿用原配置后可以提交，且不附加任何新流程覆盖。
    await user.click(screen.getByRole('radio', { name: '沿用原配置（默认）' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(posts).toEqual([{ mode: 'reparse', configuration_mode: 'inherit' }]))
  })

  it('原任务本来就是新策略时，选当前配置不算策略变更，可正常提交', async () => {
    const values = [
      { key: 'recognition_strategy', label: 'recognition_strategy', value: 'primary-with-ai-review-v1', source: 'recorded' },
      { key: 'review_policy', label: 'review_policy', value: 'ai-exception-review-v1', source: 'recorded' },
    ]
    const posts: unknown[] = []
    serveOptions()
    server.use(
      http.get(`${BASE}/imports/parent/reprocess-config`, () => HttpResponse.json({
        original: { schema: 'execution-config-v1', complete: true, source: 'recorded', values, warnings: [] },
        current: { schema: 'execution-config-v1', complete: true, source: 'recorded', values, warnings: [] },
        can_inherit: true, inherit_reason: null, current_error: null,
      })),
      recordPosts('/imports/parent/reprocess', posts),
    )
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline="mineru-region-v1" parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('radio', { name: '使用当前配置' }))
    expect(screen.queryByText(/当前配置会将原审核策略改为/)).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(posts).toEqual([{ mode: 'reparse', configuration_mode: 'current' }]))
  })

  it('v4 父任务沿用原配置可用，不隐式切换流程', async () => {
    const previews = serveReprocess()
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline="mineru-region-v1" parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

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
    render(<ReprocessDialog jobId="parent" mode="resplit" parentPipeline={RETIRED_PARENT} parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    expect(await screen.findByRole('alert')).toHaveTextContent(/父任务的旧定位流程已退役，且区域流程不支持 Markdown 重新切题/)
    expect(screen.getByRole('button', { name: '确认重新切题' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新切题' }))
    expect(posts).toHaveLength(0)
    expect(previews.every((query) => !query.includes('pipeline_version'))).toBe(true)
  })

  it.each(['zjw-question-llm-v1', 'mineru-region-v1'])('新流程父任务（%s）不能通过 Markdown 重新切题', async (pipeline) => {
    const posts: unknown[] = []
    serveReprocess()
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="resplit" parentPipeline={pipeline} parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    expect(await screen.findByRole('alert')).toHaveTextContent('新版导入不能通过 Markdown 重新切题，请显式重新解析')
    expect(screen.getByRole('button', { name: '确认重新切题' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新切题' }))
    expect(posts).toHaveLength(0)
  })

  it('非定位父任务（legacy_markdown）不受退役影响', async () => {
    const previews = serveReprocess()
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline="legacy_markdown" parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    expect(previews).toEqual(['mode=reparse'])
    expect(screen.getByRole('radio', { name: /沿用父任务流程（默认，仅流程选择）/ })).toBeChecked()
    expect(screen.queryByText(/旧定位流程已退役/)).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(posts).toEqual([{ mode: 'reparse', configuration_mode: 'inherit' }]))
  })

  it('新流程不可用时禁止重新定位，不改用旧流程', async () => {
    const previews = serveReprocess({}, { enabled: false, reason: '新流程尚未开放' })
    const posts: unknown[] = []
    server.use(recordPosts('/imports/parent/reprocess', posts))
    const user = userEvent.setup()
    render(<ReprocessDialog jobId="parent" mode="reparse" parentPipeline={RETIRED_PARENT} parentSource="local_upload" onClose={vi.fn()} onSubmitted={vi.fn()} />)

    await screen.findByText(/父任务的旧定位流程已退役。请先在上方显式选择/)
    expect(await screen.findByText(/新流程尚未开放 新流程暂不可选，不会回退其他流程/)).toBeVisible()
    expect(screen.getByRole('radio', { name: NEW_FLOW_PDF })).toBeDisabled()
    expect(screen.getByRole('button', { name: '确认重新解析' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    expect(posts).toHaveLength(0)
    expect(previews).toHaveLength(0)
  })
})

describe('导入中心的重新处理入口', () => {
  it('导入中心的实际重新解析按钮接到新流程选择，而非旧的直接请求', async () => {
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
    renderAsAdministrator(<ImportCenter />)
    await user.click(await screen.findByRole('button', { name: '展开试卷 测试试卷 的任务详情' }))
    await user.click(await screen.findByRole('button', { name: '实际执行配置' }))
    expect(await screen.findByText('120 秒')).toBeVisible()
    expect(screen.getByText('原审核配置未记录')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '重新解析' }))
    await waitFor(() => expect(screen.getByRole('radio', { name: NEW_FLOW_PDF })).toBeEnabled())
    await user.click(screen.getByRole('radio', { name: NEW_FLOW_PDF }))
    await user.click(screen.getByRole('radio', { name: '使用当前配置' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(payloads).toEqual([{ mode: 'reparse', configuration_mode: 'current', recognition_mode: 'mineru', pipeline_version: 'mineru-region-v1' }]))
    expect(await screen.findByText('已创建重新解析任务。')).toBeInTheDocument()
  })

  it('导入中心按父任务真实来源给组卷网任务选逐题流程', async () => {
    serveOptions()
    const zjwJob = { ...job, source: 'zjw', pipeline_version: 'zjw-question-llm-v1' }
    const payloads: unknown[] = []
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [zjwJob], page: 1, page_size: 20, total: 1 })),
      http.get(`${BASE}/imports/parent`, () => HttpResponse.json(zjwJob)),
      http.post(`${BASE}/imports/parent/reprocess`, async ({ request }) => {
        payloads.push(await request.json())
        return HttpResponse.json({ ...job, id: 'child' })
      }),
    )
    const user = userEvent.setup()
    renderAsAdministrator(<ImportCenter />)
    await user.click(await screen.findByRole('button', { name: '展开试卷 测试试卷 的任务详情' }))
    await user.click(await screen.findByRole('button', { name: '重新解析' }))
    await waitFor(() => expect(screen.getByRole('radio', { name: NEW_FLOW_ZJW })).toBeEnabled())
    expect(screen.queryByRole('radio', { name: NEW_FLOW_PDF })).not.toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: NEW_FLOW_ZJW }))
    await user.click(screen.getByRole('radio', { name: '使用当前配置' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '确认重新解析' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '确认重新解析' }))
    await waitFor(() => expect(payloads).toEqual([{ mode: 'reparse', configuration_mode: 'current', recognition_mode: 'vision_llm', pipeline_version: 'zjw-question-llm-v1' }]))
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
    renderAsAdministrator(<ImportCenter initialJobId="import-9" />)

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
    renderAsAdministrator(<ImportCenter />)
    await user.click(await screen.findByRole('button', { name: '展开试卷 测试试卷 的任务详情' }))
    expect(await screen.findByRole('link', { name: '查看裁剪清单 / 重开' })).toHaveAttribute('href', '/imports/crop-review?job=parent')
  })
})
