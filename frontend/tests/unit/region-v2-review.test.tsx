import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { CropReviewJob } from '@/features/imports/crop-review/CropReviewJob'
import { api, type RegionDetailV2Dto } from '@/lib/api'
import { server } from '../msw/server'
import { BUNDLE_HASH, EVIDENCE_HASH, WARNING_TOKEN, regionV2Detail, v2Question } from '../fixtures/region-review-v2'

const BASE = 'http://localhost:3000/api/v1'
let created: string[] = []
let revoked: string[] = []
beforeEach(() => {
  created = []
  revoked = []
  URL.createObjectURL = vi.fn(() => {
    const url = `blob:region-v2-${created.length}`
    created.push(url)
    return url
  })
  URL.revokeObjectURL = vi.fn((url: string) => revoked.push(url))
})
afterEach(() => vi.restoreAllMocks())

function serve(initial: RegionDetailV2Dto = regionV2Detail()) {
  let current = initial
  const confirms: unknown[] = []
  const saves: unknown[] = []
  const reopens: unknown[] = []
  const pages: number[] = []
  server.use(
    http.get(`${BASE}/imports/v2-job/regions`, () => HttpResponse.json(current)),
    http.get(`${BASE}/imports/v2-job/pages/:page/preview`, ({ params }) => {
      pages.push(Number(params.page))
      return new HttpResponse('png', { headers: { 'content-type': 'image/png' } })
    }),
    http.get(`${BASE}/imports/v2-job/bundles/:question/images/:part`, () => new HttpResponse('png', { headers: { 'content-type': 'image/png' } })),
    http.get(`${BASE}/imports/v2-job/bundles/:question/pdf`, () => new HttpResponse('%PDF-test', { headers: { 'content-type': 'application/pdf' } })),
    http.put(`${BASE}/imports/v2-job/regions`, async ({ request }) => {
      saves.push(await request.json())
      current = { ...current, revision: current.revision + 1, draft_bundle_hashes: { q1: BUNDLE_HASH } }
      return HttpResponse.json(current)
    }),
    http.post(`${BASE}/imports/v2-job/regions/confirm`, async ({ request }) => {
      confirms.push(await request.json())
      current = { ...current, status: 'queued', confirmed_revision: current.revision, bundle_confirmation: { ...current.bundle_confirmation, active: true, confirmed_revision: current.revision } }
      return HttpResponse.json({ confirmed: true, dispatched: true, revision: current.revision })
    }),
    http.post(`${BASE}/imports/v2-job/regions/reopen`, async ({ request }) => {
      reopens.push(await request.json())
      current = regionV2Detail({ revision: current.revision + 1, draft_bundle_hashes: { q1: null } })
      return HttpResponse.json(current)
    }),
  )
  return { confirms, saves, reopens, pages }
}

function imageLoaded(element: HTMLElement) {
  Object.defineProperty(element, 'naturalWidth', { configurable: true, value: 600 })
  Object.defineProperty(element, 'naturalHeight', { configurable: true, value: 800 })
  fireEvent.load(element)
}
async function loadMaterial() {
  imageLoaded(await screen.findByRole('img', { name: '材料 q1 片段 q1p1' }))
}
async function reviewPage(user: ReturnType<typeof userEvent.setup>, page: number) {
  await user.click(screen.getByRole('button', { name: `第 ${page} 页` }))
  imageLoaded(await screen.findByRole('img', { name: `第 ${page} 页原页` }))
  await user.click(screen.getByRole('checkbox', { name: `已核对第 ${page} 页原件与覆盖` }))
}

describe('第一次人工裁剪审核', () => {
  it('不自动勾选原页或接受警告，全部显式核对后发送精确确认请求', async () => {
    const calls = serve(regionV2Detail({ warning_tokens: [WARNING_TOKEN], diagnostics: [{ code: 'touching_edge', severity: 'warning', block_id: 'b1', page_no: 1, rect: [100, 200, 800, 400], question_keys: ['q1'], token: WARNING_TOKEN }] }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await loadMaterial()
    expect(calls.pages).toEqual([1])
    expect(screen.getByRole('checkbox', { name: '已核对第 1 页原件与覆盖' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: `接受警告 ${WARNING_TOKEN}` })).not.toBeChecked()
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeDisabled()
    await reviewPage(user, 1)
    await reviewPage(user, 2)
    await user.type(screen.getByLabelText(`警告理由 ${WARNING_TOKEN}`), '该块靠近页边，但原件文字与图形均完整')
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeDisabled()
    await user.click(screen.getByRole('checkbox', { name: `接受警告 ${WARNING_TOKEN}` }))
    await user.click(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' }))
    await waitFor(() => expect(calls.confirms).toEqual([{
      expected_revision: 1, accepted_warnings: [WARNING_TOKEN], evidence_hash: EVIDENCE_HASH,
      page_reviewed: [1, 2], accepted_warning_reasons: { [WARNING_TOKEN]: '该块靠近页边，但原件文字与图形均完整' }, bundle_hashes: { q1: BUNDLE_HASH },
    }]))
    expect(await screen.findByText(/已确认裁剪，进入视觉精识别/)).toBeInTheDocument()
    expect(screen.getByLabelText('题号')).toBeDisabled()
  })

  it('初始 hash 为空要求先保存，不猜摘要也不隐式确认', async () => {
    const calls = serve(regionV2Detail({ draft_bundle_hashes: { q1: null }, questions: [v2Question({ draft_bundle_hash: null })] }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    expect(await screen.findByText(/材料摘要为空，请先保存修订/)).toBeInTheDocument()
    expect(calls.confirms).toEqual([])
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '保存修订' }))
    await waitFor(() => expect(calls.saves).toHaveLength(1))
    expect(calls.saves[0]).toMatchObject({ expected_revision: 1, manifest: { schema_version: 'question-regions-v2', shared_materials: [], manual_regions: [], block_overrides: [] } })
    expect(JSON.stringify(calls.saves[0])).not.toMatch(/draft_bundle_hash|preview_urls|pdf_url/)
    expect(calls.confirms).toEqual([])
    expect(await screen.findByText(/裁剪修订 v2 已保存/)).toBeInTheDocument()
  })

  it('未保存编辑使原页勾选失效并阻止确认', async () => {
    const calls = serve()
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await loadMaterial()
    await reviewPage(user, 1)
    await reviewPage(user, 2)
    await waitFor(() => expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeEnabled())
    await user.clear(screen.getByLabelText('题号'))
    await user.type(screen.getByLabelText('题号'), '人工题号')
    expect(screen.getByText(/存在未保存编辑/)).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '已核对第 2 页原件与覆盖' })).not.toBeChecked()
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeDisabled()
    expect(calls.confirms).toEqual([])
  })

  it('reviewed=true 不清除硬错误，原始 OCR 只读且可筛选块', async () => {
    const calls = serve(regionV2Detail({
      hard_errors: [{ code: 'exclusive_pollution', severity: 'error', block_id: 'b1', page_no: 1, question_keys: ['q1'], token: 'hard' }],
      errors: [{ question_key: 'q1', code: 'exclusive_pollution' }],
      questions: [v2Question({ valid: false, errors: ['exclusive_pollution'], reviewed: true })],
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await user.selectOptions(screen.getByLabelText('块筛选'), 'hard')
    expect(screen.getByText('1. 原始 OCR 文本')).toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: /OCR/ })).not.toBeInTheDocument()
    expect(screen.getAllByText(/exclusive_pollution/).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeDisabled()
    expect(calls.confirms).toEqual([])
  })

  it('原页加载失败或图像解码失败均不能核对或确认，不显示模拟图', async () => {
    const calls = serve()
    server.use(http.get(`${BASE}/imports/v2-job/pages/1/preview`, () => HttpResponse.json({}, { status: 403 })))
    render(<CropReviewJob jobId="v2-job" />)
    expect(await screen.findByText(/第 1 页原页加载失败/)).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '已核对第 1 页原件与覆盖' })).toBeDisabled()
    expect(screen.queryByRole('img', { name: /模拟试卷/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeDisabled()
    expect(calls.confirms).toEqual([])
    server.use(http.get(`${BASE}/imports/v2-job/pages/1/preview`, () => new HttpResponse('png')))
    await userEvent.click(screen.getByRole('button', { name: '重试原页' }))
    fireEvent.error(await screen.findByRole('img', { name: '第 1 页原页' }))
    expect(await screen.findByText(/原页图像无法显示/)).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '已核对第 1 页原件与覆盖' })).toBeDisabled()
  })

  it('材料或 PDF 加载失败保留错误并阻止确认', async () => {
    serve()
    const user = userEvent.setup()
    server.use(http.get(`${BASE}/imports/v2-job/bundles/q1/pdf`, () => HttpResponse.json({}, { status: 409 })))
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await loadMaterial()
    await reviewPage(user, 1)
    await reviewPage(user, 2)
    await user.click(screen.getByRole('button', { name: '加载本题 PDF' }))
    expect(await screen.findByText(/材料 PDF 加载失败/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeDisabled()
  })

  it.each([403, 409])('保存返回 %s 保留用户输入并提示权限或刷新冲突', async (status) => {
    serve()
    server.use(http.put(`${BASE}/imports/v2-job/regions`, () => HttpResponse.json({ error: { code: status === 403 ? 'PERMISSION_DENIED' : 'VERSION_CONFLICT', message: 'blocked' } }, { status })))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await user.type(await screen.findByLabelText('题号'), '保留')
    await user.click(screen.getByRole('button', { name: '保存修订' }))
    expect(await screen.findByText(status === 403 ? /没有.*权限.*输入已保留/ : /刷新.*输入已保留/)).toBeInTheDocument()
    expect(screen.getByLabelText('题号')).toHaveValue('1保留')
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeDisabled()
  })

  it('保存期间的新编辑不被旧响应覆盖，valid/errors/hash 仍以服务器为准', async () => {
    serve()
    let release: (() => void) | undefined
    let requested = false
    server.use(http.put(`${BASE}/imports/v2-job/regions`, async () => {
      requested = true
      await new Promise<void>((resolve) => { release = resolve })
      return HttpResponse.json(regionV2Detail({ revision: 2, questions: [v2Question({ question_no: '2', valid: false, errors: ['server_hard_error'] })], errors: [{ question_key: 'q1', code: 'server_hard_error' }], draft_bundle_hashes: { q1: null } }))
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    const number = await screen.findByLabelText('题号')
    await user.clear(number)
    await user.type(number, '2')
    await user.click(screen.getByRole('button', { name: '保存修订' }))
    await waitFor(() => expect(requested).toBe(true))
    await user.clear(number)
    await user.type(number, '3')
    release?.()
    expect(await screen.findByText(/保存期间的新编辑已保留/)).toBeInTheDocument()
    expect(screen.getByLabelText('题号')).toHaveValue('3')
    expect(screen.getAllByText(/server_hard_error/).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeDisabled()
  })

  it('已确认清单只读，明确重开后清除旧确认和勾选，重开不开始识别', async () => {
    const calls = serve(regionV2Detail({ status: 'running', confirmed_revision: 1, bundle_confirmation: { active: true, confirmed_revision: 1, questions: { q1: { bundle_hash: BUNDLE_HASH, region_revision: 1 } } } }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    expect(await screen.findByLabelText('题号')).toBeDisabled()
    expect(calls.reopens).toEqual([])
    await user.click(screen.getByRole('button', { name: '重开裁剪' }))
    expect(calls.reopens).toEqual([])
    await user.click(screen.getByRole('button', { name: '确认重开裁剪' }))
    await waitFor(() => expect(calls.reopens).toEqual([{ expected_revision: 1 }]))
    expect(await screen.findByText(/已重开为修订 v2/)).toBeInTheDocument()
    expect(screen.getByLabelText('题号')).toBeEnabled()
    expect(screen.getByRole('checkbox', { name: '已核对第 1 页原件与覆盖' })).not.toBeChecked()
    expect(calls.confirms).toEqual([])
  })

  it.each([
    [409, 'VERSION_CONFLICT', '裁剪清单不是最新修订', /刷新.*输入已保留/],
    [422, 'VALIDATION_ERROR', '已正式发布或已建立正式关联的候选不能重开裁剪，请显式重新处理', /请显式重新处理/],
  ])('重开失败 %s 保留当前只读修订且不偷偷重跑', async (status, code, message, expected) => {
    const calls = serve(regionV2Detail({ status: 'succeeded', confirmed_revision: 1 }))
    server.use(http.post(`${BASE}/imports/v2-job/regions/reopen`, () => HttpResponse.json({ error: { code, message } }, { status: Number(status) })))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await user.click(await screen.findByRole('button', { name: '重开裁剪' }))
    await user.click(screen.getByRole('button', { name: '确认重开裁剪' }))
    expect(await screen.findByText(expected)).toBeInTheDocument()
    expect(screen.getByLabelText('题号')).toBeDisabled()
    expect(calls.confirms).toEqual([])
  })

  it('切换原页 abort 旧请求，卸载 revoke 材料与原页 blob', async () => {
    serve()
    const get = vi.spyOn(api, 'get')
    let release: (() => void) | undefined
    server.use(http.get(`${BASE}/imports/v2-job/pages/1/preview`, async () => {
      await new Promise<void>((resolve) => { release = resolve })
      return new HttpResponse('old-png')
    }))
    const user = userEvent.setup()
    const view = render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await loadMaterial()
    const oldSignal = get.mock.calls.find(([path]) => path === '/imports/v2-job/pages/1/preview')?.[1]?.signal
    expect(oldSignal?.aborted).toBe(false)
    await user.click(screen.getByRole('button', { name: '第 2 页' }))
    await screen.findByRole('img', { name: '第 2 页原页' })
    expect(oldSignal?.aborted).toBe(true)
    release?.()
    view.unmount()
    expect(revoked).toEqual(expect.arrayContaining(created))
  })

  it('刷新同一修订也重新建立可核对的资源状态，不沿用旧勾选', async () => {
    serve()
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await loadMaterial()
    await reviewPage(user, 1)
    await reviewPage(user, 2)
    await user.click(screen.getByRole('button', { name: '刷新服务端详情' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新服务端详情' })).toBeEnabled())
    expect(screen.getByRole('checkbox', { name: '已核对第 2 页原件与覆盖' })).not.toBeChecked()
    await loadMaterial()
    await reviewPage(user, 2)
    await reviewPage(user, 1)
    expect(screen.getByRole('button', { name: '确认裁剪并开始视觉精识别' })).toBeEnabled()
  })

  it('界面手工补框保存包含具体理由、替代块与独立答案解析状态', async () => {
    const calls = serve()
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await user.click(await screen.findByRole('button', { name: '手工补框' }))
    expect(screen.getByRole('button', { name: '保存修订' })).toBeDisabled()
    await user.type(screen.getByLabelText('片段 manual-p1 修改理由'), '补齐 OCR 漏掉的解析，保留原始块')
    await user.selectOptions(screen.getByLabelText('片段 manual-p1 角色'), 'solution')
    await user.click(screen.getByText('替代源块（原始证据不会删除）'))
    await user.click(screen.getByRole('checkbox', { name: '片段 manual-p1 替代块 b1' }))
    await user.selectOptions(screen.getByLabelText('答案状态'), 'not_selected')
    await user.click(screen.getByRole('button', { name: '保存修订' }))
    await waitFor(() => expect(calls.saves).toHaveLength(1))
    expect(calls.saves[0]).toMatchObject({ expected_revision: 1, manifest: {
      questions: [expect.objectContaining({ answer_status: 'not_selected', solution_status: 'linked' })],
      manual_regions: [{ manual_id: 'manual-p1', owner_type: 'question', owner_key: 'q1', question_key: 'q1', page_no: 1, rect: [80, 120, 920, 300], role: 'solution', reason: '补齐 OCR 漏掉的解析，保留原始块', replaces_block_ids: ['b1'] }],
    } })
  })

  it('低置信警告也必须逐条写理由，不能用无理由 reviewed 复选框绕过', async () => {
    const low = 'r1:aaaaaaaaaaaa:q1:low_confidence'
    serve(regionV2Detail({ warning_tokens: [low], low_confidence: [low], questions: [v2Question({ confidence: 0.6, warnings: ['low_confidence'] })] }))
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    expect(screen.queryByRole('checkbox', { name: /已核对本题低置信区域/ })).not.toBeInTheDocument()
    expect(screen.getByLabelText(`警告理由 ${low}`)).toHaveValue('')
    expect(screen.getByRole('checkbox', { name: `接受警告 ${low}` })).toBeDisabled()
  })

  it('点击带页码的硬错误切到该原页，并在证据列表标出对应块', async () => {
    const calls = serve(regionV2Detail({
      hard_errors: [{ code: 'exclusive_pollution', severity: 'error', block_id: 'footer', page_no: 2, question_keys: ['q1'], token: 'hard-footer' }],
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    expect(screen.getByRole('button', { name: '第 1 页' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByText('诊断定位')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /footer · exclusive_pollution · 第 2 页 · 定位到原页/ }))
    expect(screen.getByRole('button', { name: '第 2 页' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('heading', { name: '原页与块证据 · 第 2 页' })).toBeInTheDocument()
    const marked = screen.getByRole('button', { name: /^footer\b.*text/ })
    expect(marked).toHaveAttribute('aria-current', 'true')
    expect(marked).toHaveTextContent('诊断定位')
    expect(calls.saves).toEqual([])
    expect(calls.confirms).toEqual([])
  })

  it('点击本页诊断标出对应块，不换页也不改清单或自动确认', async () => {
    const calls = serve(regionV2Detail({
      diagnostics: [{ code: 'touching_edge', severity: 'warning', block_id: 'b1', page_no: 1, rect: [100, 200, 800, 400], question_keys: ['q1'], token: WARNING_TOKEN }],
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    expect(screen.queryByText('诊断定位')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /touching_edge · q1 · 第 1 页 · 定位到原页/ }))
    expect(screen.getByRole('button', { name: '第 1 页' })).toHaveAttribute('aria-pressed', 'true')
    const marked = screen.getByRole('button', { name: /^b1\b.*text/ })
    expect(marked).toHaveAttribute('aria-current', 'true')
    expect(marked).toHaveTextContent('诊断定位')
    expect(screen.getByText('1. 原始 OCR 文本')).toBeInTheDocument()
    expect(calls.saves).toEqual([])
    expect(calls.confirms).toEqual([])
  })
  it('搜索会隐藏定位目标时，点击硬错误先清空搜索再标出目标块', async () => {
    const calls = serve(regionV2Detail({
      hard_errors: [{ code: 'exclusive_pollution', severity: 'error', block_id: 'footer', page_no: 2, question_keys: ['q1'], token: 'hard-footer' }],
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await user.type(screen.getByLabelText('搜索块证据'), 'b1')
    expect(screen.getByLabelText('搜索块证据')).toHaveValue('b1')
    await user.click(screen.getByRole('button', { name: /footer · exclusive_pollution · 第 2 页 · 定位到原页/ }))
    expect(screen.getByRole('button', { name: '第 2 页' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('搜索块证据')).toHaveValue('')
    const marked = screen.getByRole('button', { name: /^footer\b.*text/ })
    expect(marked).toHaveAttribute('aria-current', 'true')
    expect(marked).toHaveTextContent('诊断定位')
    expect(calls.saves).toEqual([])
    expect(calls.confirms).toEqual([])
  })

  it('筛选会隐藏定位目标时，点击本页诊断先回到全部筛选再标出目标块', async () => {
    const calls = serve(regionV2Detail({
      diagnostics: [{ code: 'touching_edge', severity: 'warning', block_id: 'b1', page_no: 1, rect: [100, 200, 800, 400], question_keys: ['q1'], token: WARNING_TOKEN }],
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await user.selectOptions(screen.getByLabelText('块筛选'), 'unresolved')
    expect(screen.getByText('本页没有匹配的块证据。')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /touching_edge · q1 · 第 1 页 · 定位到原页/ }))
    expect(screen.getByLabelText('块筛选')).toHaveValue('all')
    const marked = screen.getByRole('button', { name: /^b1\b.*text/ })
    expect(marked).toHaveAttribute('aria-current', 'true')
    expect(marked).toHaveTextContent('诊断定位')
    expect(calls.saves).toEqual([])
    expect(calls.confirms).toEqual([])
  })

  it('没有页码的硬错误不可点、说明无法定位，也不改变当前页', async () => {
    const calls = serve(regionV2Detail({
      hard_errors: [{ code: 'unknown_block_override', severity: 'error', block_id: 'ghost', page_no: null, question_keys: [], token: 'hard-no-page' }],
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    expect(screen.queryByRole('button', { name: /unknown_block_override/ })).not.toBeInTheDocument()
    await user.click(screen.getByText(/ghost · unknown_block_override · 缺少可定位页码或块 ID，无法定位到原页/))
    expect(screen.getByRole('button', { name: '第 1 页' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('heading', { name: '原页与块证据 · 第 1 页' })).toBeInTheDocument()
    expect(screen.queryByText('诊断定位')).not.toBeInTheDocument()
    expect(calls.saves).toEqual([])
    expect(calls.confirms).toEqual([])
  })
})
