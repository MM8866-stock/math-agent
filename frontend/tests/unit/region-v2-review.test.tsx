// 模块职责：前端自动化测试（frontend/tests/unit/region-v2-review.test.tsx）。

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { CropReviewJob } from '@/features/imports/crop-review/CropReviewJob'
import { api, type RegionDetailV2Dto, type RegionPartV2Dto } from '@/lib/api'
import { server } from '../msw/server'
import { BUNDLE_HASH, EVIDENCE_HASH, WARNING_TOKEN, regionV2Detail, v2Part, v2Question } from '../fixtures/region-review-v2'

const BASE = 'http://localhost:3000/api/v1'
const CONFIRM = '确认裁剪并开始视觉精识别'
const MARK_PAGE = '本页没问题，下一页'
const RECT = [100.12, 200.23, 800.34, 400.45]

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

function png() {
  return new HttpResponse('png', { headers: { 'content-type': 'image/png' } })
}

function serve(initial: RegionDetailV2Dto = regionV2Detail()) {
  let current = initial
  const confirms: unknown[] = []
  const saves: unknown[] = []
  const reopens: unknown[] = []
  const pages: number[] = []
  const previews: string[] = []
  server.use(
    http.get(`${BASE}/imports/v2-job/regions`, () => HttpResponse.json(current)),
    http.get(`${BASE}/imports/v2-job/pages/:page/preview`, ({ params }) => {
      pages.push(Number(params.page))
      return png()
    }),
    http.get(`${BASE}/imports/v2-job/regions/:question/preview`, ({ params }) => {
      previews.push(String(params.question))
      return png()
    }),
    http.put(`${BASE}/imports/v2-job/regions`, async ({ request }) => {
      const body = await request.json() as { manifest: { questions: { question_key: string; parts: RegionPartV2Dto[] }[] } }
      saves.push(body)
      // 服务端按提交的清单重算：几何以提交值为准，valid/errors/preview_urls 等仍归服务端。
      const submitted = new Map(body.manifest.questions.map((question) => [question.question_key, question]))
      current = {
        ...current, revision: current.revision + 1,
        draft_bundle_hashes: { ...current.draft_bundle_hashes, q1: BUNDLE_HASH },
        questions: current.questions.map((question) => {
          const patch = submitted.get(question.question_key)
          return patch
            ? { ...question, parts: patch.parts.map((part) => ({ ...part })), draft_bundle_hash: BUNDLE_HASH }
            : question
        }),
      }
      return HttpResponse.json(current)
    }),
    http.post(`${BASE}/imports/v2-job/regions/confirm`, async ({ request }) => {
      confirms.push(await request.json())
      current = {
        ...current, status: 'queued', confirmed_revision: current.revision,
        bundle_confirmation: { ...current.bundle_confirmation, active: true, confirmed_revision: current.revision },
      }
      return HttpResponse.json({ confirmed: true, dispatched: true, revision: current.revision })
    }),
    http.post(`${BASE}/imports/v2-job/regions/reopen`, async ({ request }) => {
      reopens.push(await request.json())
      current = regionV2Detail({ revision: current.revision + 1, draft_bundle_hashes: { q1: null }, questions: [v2Question({ draft_bundle_hash: null })] })
      return HttpResponse.json(current)
    }),
  )
  return { confirms, saves, reopens, pages, previews }
}

/** jsdom 不会真正解码图片；显式给出尺寸再触发 load，等价于浏览器加载成功。 */
function decoded(element: HTMLElement, width = 600, height = 800) {
  Object.defineProperty(element, 'naturalWidth', { configurable: true, value: width })
  Object.defineProperty(element, 'naturalHeight', { configurable: true, value: height })
  fireEvent.load(element)
}
const pageButton = (page: number) => screen.getByRole('button', { name: `第 ${page} 页` })
const confirmButton = () => screen.getByRole('button', { name: CONFIRM })
const markButton = () => screen.getByRole('button', { name: MARK_PAGE })
const questionRow = (label: RegExp) => screen.getByRole('button', { name: label })

async function readyPage(page: number) {
  decoded(await screen.findByRole('img', { name: `第 ${page} 页原页` }))
}
/** 打开某页并点“本页没问题，下一页”；核对后会自动跳到下一个未核对页。 */
async function reviewPage(user: ReturnType<typeof userEvent.setup>, page: number) {
  if (pageButton(page).getAttribute('aria-pressed') !== 'true') await user.click(pageButton(page))
  await readyPage(page)
  await user.click(markButton())
}
async function viewMaterial(question = '第 1 题', partId = 'q1p1') {
  decoded(await screen.findByRole('img', { name: `${question} 裁剪预览 ${partId}` }))
}
async function openQuestion(user: ReturnType<typeof userEvent.setup>, label: RegExp) {
  await user.click(questionRow(label))
}
/** 画布默认没有布局尺寸，pointer 坐标换算需要一个真实矩形。 */
function layout(surface: HTMLElement, width = 600, height = 400) {
  const rect = { left: 0, top: 0, width, height, right: width, bottom: height, x: 0, y: 0, toJSON: () => ({}) }
  surface.getBoundingClientRect = () => rect as DOMRect
}

describe('第一次人工裁剪审核', () => {
  it('逐页核对并看过材料后才允许确认，且只发送人工明确给出的证据', async () => {
    const calls = serve(regionV2Detail({
      warning_tokens: [WARNING_TOKEN],
      diagnostics: [{ code: 'touching_edge', severity: 'warning', block_id: 'b1', page_no: 1, rect: [100, 200, 800, 400], question_keys: ['q1'], token: WARNING_TOKEN }],
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })

    expect(pageButton(1)).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText(/已核对 0\/2 页/)).toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
    expect(calls.confirms).toEqual([])

    await viewMaterial()
    await reviewPage(user, 1)
    expect(screen.getByText(/已核对 1\/2 页/)).toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
    await reviewPage(user, 2)

    await user.type(screen.getByLabelText(`警告理由 ${WARNING_TOKEN}`), '该块靠近页边，但原件文字与图形均完整')
    // 写了理由但没勾选接受，仍然不能确认。
    expect(confirmButton()).toBeDisabled()
    await user.click(screen.getByRole('checkbox', { name: `接受警告 ${WARNING_TOKEN}` }))
    expect(confirmButton()).toBeEnabled()
    await user.click(confirmButton())

    await waitFor(() => expect(calls.confirms).toEqual([{
      expected_revision: 1, accepted_warnings: [WARNING_TOKEN], evidence_hash: EVIDENCE_HASH,
      confirmation_mode: 'individual', page_reviewed: [1, 2],
      accepted_warning_reasons: { [WARNING_TOKEN]: '该块靠近页边，但原件文字与图形均完整' },
      bundle_hashes: { q1: BUNDLE_HASH },
    }]))
    expect(await screen.findByText(/已确认裁剪，进入视觉精识别/)).toBeInTheDocument()
    await user.click(pageButton(1))
    await openQuestion(user, /第 1 题/)
    expect(screen.getByLabelText('题号')).toBeDisabled()
  })

  it('一键确认整卷无需逐页或预览记录，弹窗确认后接受全部非硬性警告且理由可空', async () => {
    const calls = serve(regionV2Detail({ warning_tokens: [WARNING_TOKEN] }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    expect(confirmButton()).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '一键确认全部裁剪' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('当前试卷共 1 题')
    expect(screen.getByRole('dialog')).toHaveTextContent('全部非硬性警告')
    expect(calls.confirms).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: '确认全部裁剪' }))
    await waitFor(() => expect(calls.confirms).toEqual([{
      expected_revision: 1, confirmation_mode: 'bulk', accepted_warnings: [WARNING_TOKEN],
      accepted_warning_reasons: { [WARNING_TOKEN]: '' }, evidence_hash: EVIDENCE_HASH,
      bundle_hashes: { q1: BUNDLE_HASH }, page_reviewed: [],
    }]))
  })

  it('逐页流程接受空理由的警告', async () => {
    const calls = serve(regionV2Detail({ warning_tokens: [WARNING_TOKEN] }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await viewMaterial()
    await reviewPage(user, 1)
    await reviewPage(user, 2)
    await user.click(screen.getByRole('checkbox', { name: `接受警告 ${WARNING_TOKEN}` }))
    expect(confirmButton()).toBeEnabled()
    await user.click(confirmButton())
    await waitFor(() => expect(calls.confirms).toHaveLength(1))
    expect(calls.confirms[0]).toMatchObject({ confirmation_mode: 'individual', accepted_warning_reasons: { [WARNING_TOKEN]: '' } })
  })

  it('材料摘要为空时先保存，不猜摘要也不隐式确认', async () => {
    const calls = serve(regionV2Detail({ draft_bundle_hashes: { q1: null }, questions: [v2Question({ draft_bundle_hash: null })] }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)

    expect(await screen.findByText(/部分题目还没有裁剪预览，请先保存/)).toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
    expect(calls.confirms).toEqual([])

    await user.click(screen.getByRole('button', { name: '重新校验并保存' }))
    await waitFor(() => expect(calls.saves).toHaveLength(1))
    expect(calls.saves[0]).toMatchObject({
      expected_revision: 1,
      manifest: { schema_version: 'question-regions-v2', shared_materials: [], manual_regions: [], block_overrides: [] },
    })
    expect(JSON.stringify(calls.saves[0])).not.toMatch(/draft_bundle_hash|preview_urls|pdf_url/)
    expect(calls.confirms).toEqual([])
    expect(await screen.findByText(/已保存为修订 v2/)).toBeInTheDocument()
  })

  it('旧版片段数量错误不再产生本地限制，仍需显式保存恢复服务端状态', async () => {
    const parts = Array.from({ length: 8 }, (_, index) => v2Part({
      part_id: `q1p${index + 1}`, rect: [100, 100 + index * 80, 800, 150 + index * 80],
      block_ids: [`b${index + 1}`],
    }))
    const calls = serve(regionV2Detail({
      questions: [v2Question({ valid: false, errors: ['too_many_parts'], parts, draft_bundle_hash: null })],
      draft_bundle_hashes: { q1: null },
      errors: [{ question_key: 'q1', code: 'too_many_parts' }],
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })

    expect(screen.queryByText(/需要 1–6 个片段/)).not.toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '重新校验并保存' }))
    await waitFor(() => expect(calls.saves).toHaveLength(1))
    expect(calls.saves[0]).toMatchObject({ expected_revision: 1, manifest: { questions: [expect.objectContaining({ parts: expect.arrayContaining([expect.objectContaining({ part_id: 'q1p8' })]) })] } })
    expect(calls.confirms).toEqual([])
  })

  it('用方向键微调题框会写入人工理由，并使该页核对失效、保存后也不自动恢复', async () => {
    const calls = serve()
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await viewMaterial()
    await reviewPage(user, 1)
    await reviewPage(user, 2)
    await waitFor(() => expect(confirmButton()).toBeEnabled())

    await user.click(pageButton(1))
    await readyPage(1)
    const box = screen.getByRole('button', { name: '1' })
    await user.click(box)
    fireEvent.keyDown(box, { key: 'ArrowRight' })

    expect(screen.getByText(/有 \d+ 处修改未保存/)).toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
    expect(pageButton(1)).not.toHaveTextContent('✓')
    expect(pageButton(2)).toHaveTextContent('✓')

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(calls.saves).toHaveLength(1))
    const manifest = (calls.saves[0] as { manifest: { questions: { parts: Record<string, unknown>[] }[] } }).manifest
    expect(manifest.questions[0]!.parts[0]).toMatchObject({
      part_id: 'q1p1', source: 'manual_override', reason: '第 1 页在原页上调整 1 的范围',
    })
    expect(manifest.questions[0]!.parts[0]!.rect).not.toEqual(RECT)
    // 服务端接受保存也不代表这页重新核对过。
    expect(pageButton(1)).not.toHaveTextContent('✓')
    expect(screen.getByText(/已核对 1\/2 页/)).toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
  })

  it('在原页拖出新框会新建题目，并带上自动修改理由与人工记录', async () => {
    const calls = serve()
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    const surface = screen.getByRole('application', { name: '第 1 页原页裁剪画布' })
    await readyPage(1)
    layout(surface)

    fireEvent.pointerDown(surface, { button: 0, clientX: 60, clientY: 40, pointerId: 1 })
    fireEvent.pointerMove(surface, { clientX: 300, clientY: 200, pointerId: 1 })
    fireEvent.pointerUp(surface, { clientX: 300, clientY: 200, pointerId: 1 })

    await openQuestion(user, /题 manualq1/)
    expect(screen.getByLabelText('题号')).toHaveValue('')
    expect(screen.getByText(/有 \d+ 处修改未保存/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(calls.saves).toHaveLength(1))
    const manifest = (calls.saves[0] as { manifest: { questions: { question_key: string; parts: Record<string, unknown>[] }[]; manual_regions: Record<string, unknown>[] } }).manifest
    const added = manifest.questions.find((question) => question.question_key === 'manualq1')
    expect(added?.parts[0]).toMatchObject({
      part_id: 'manual-p1', page_no: 1, role: 'question', source: 'manual_region',
      reason: '第 1 页在原页上手工补框', rect: [100, 100, 500, 500],
    })
    expect(manifest.manual_regions).toEqual([expect.objectContaining({
      manual_id: 'manual-p1', owner_type: 'question', owner_key: 'manualq1', page_no: 1, rect: [100, 100, 500, 500],
    })])
  })

  it('服务端硬错误不会被逐页核对掩盖，无归属的硬错误在高级区说明', async () => {
    const calls = serve(regionV2Detail({
      hard_errors: [
        { code: 'exclusive_pollution', severity: 'error', block_id: 'b1', page_no: 1, question_keys: ['q1'], token: 'hard' },
        { code: 'unknown_block_override', severity: 'error', block_id: 'ghost', page_no: null, question_keys: [], token: 'hard-no-page' },
      ],
      errors: [{ question_key: 'q1', code: 'exclusive_pollution' }],
      questions: [v2Question({ valid: false, errors: ['exclusive_pollution'], reviewed: true })],
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })

    expect(screen.getByText(/还有 1 处待修/)).toBeInTheDocument()
    expect(pageButton(1)).toHaveAttribute('title', expect.stringContaining('1 道题待修'))
    await openQuestion(user, /第 1 题/)
    expect(screen.getByText(/待修：框里混入了其他题的内容/)).toBeInTheDocument()

    await viewMaterial()
    await readyPage(1)
    // 本页还有待修题（原页已成功加载，所以禁用只可能来自待修）：不许声称“本页没问题”。
    expect(markButton()).toBeDisabled()
    expect(screen.getByText(/先修好本页待修题并保存/)).toBeInTheDocument()
    await reviewPage(user, 2)
    expect(pageButton(2)).toHaveTextContent('✓')
    expect(screen.getByText(/还有 1 处待修/)).toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
    expect(calls.confirms).toEqual([])

    await user.click(screen.getByRole('button', { name: '高级' }))
    expect(screen.getByText('ghost · unknown_block_override')).toBeInTheDocument()
  })

  it('原页加载失败不显示模拟图，解码失败也不允许核对', async () => {
    const calls = serve()
    const user = userEvent.setup()
    server.use(http.get(`${BASE}/imports/v2-job/pages/1/preview`, () => HttpResponse.json({ error: { code: 'PERMISSION_DENIED', message: 'no' } }, { status: 403 })))
    render(<CropReviewJob jobId="v2-job" />)

    expect(await screen.findByText(/第 1 页原页加载失败/)).toBeInTheDocument()
    expect(markButton()).toBeDisabled()
    expect(screen.queryByRole('img', { name: /模拟|占位/ })).not.toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
    expect(calls.confirms).toEqual([])

    server.use(http.get(`${BASE}/imports/v2-job/pages/1/preview`, () => new HttpResponse('png')))
    await user.click(screen.getByRole('button', { name: '重试原页' }))
    fireEvent.error(await screen.findByRole('img', { name: '第 1 页原页' }))

    expect(await screen.findByText(/原页图像无法显示/)).toBeInTheDocument()
    expect(markButton()).toBeDisabled()
    expect(confirmButton()).toBeDisabled()
  })

  it('裁剪预览加载失败时不放行确认，重试成功并看过预览后才继续', async () => {
    serve()
    const user = userEvent.setup()
    server.use(http.get(`${BASE}/imports/v2-job/regions/q1/preview`, () => HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: '材料摘要与当前版本不一致' } }, { status: 409 })))
    render(<CropReviewJob jobId="v2-job" />)

    expect(await screen.findByText(/预览加载失败/)).toBeInTheDocument()
    expect(screen.getByText(/道题的裁剪预览尚未显示过/)).toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()

    server.use(http.get(`${BASE}/imports/v2-job/regions/q1/preview`, () => png()))
    await user.click(screen.getByRole('button', { name: '重试' }))
    decoded(await screen.findByRole('img', { name: '第 1 题 裁剪预览 q1p1' }))

    await waitFor(() => expect(screen.queryByText(/道题的裁剪预览尚未显示过/)).not.toBeInTheDocument())
  })

  it.each([403, 409])('保存返回 %s 时保留用户输入并给出可操作提示', async (status) => {
    const calls = serve()
    server.use(http.put(`${BASE}/imports/v2-job/regions`, () => HttpResponse.json(
      { error: { code: status === 403 ? 'PERMISSION_DENIED' : 'VERSION_CONFLICT', message: 'blocked' } }, { status },
    )))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await openQuestion(user, /第 1 题/)
    const input = screen.getByLabelText('题号')
    await user.clear(input)
    await user.type(input, '人工题号')
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    expect(await screen.findByText(status === 403 ? /没有执行此操作的权限/ : /已变化，请显式刷新/)).toBeInTheDocument()
    expect(input).toHaveValue('人工题号')
    expect(input).toBeEnabled()
    expect(confirmButton()).toBeDisabled()
    expect(calls.confirms).toEqual([])
  })

  it('保存期间的新修改不被旧响应覆盖，服务端错误与摘要仍以服务器为准', async () => {
    const calls = serve()
    let release: (() => void) | undefined
    let requested = false
    server.use(http.put(`${BASE}/imports/v2-job/regions`, async () => {
      requested = true
      await new Promise<void>((resolve) => { release = resolve })
      return HttpResponse.json(regionV2Detail({
        revision: 2, draft_bundle_hashes: { q1: null },
        questions: [v2Question({ question_no: '2', draft_bundle_hash: null, valid: false, errors: ['exclusive_pollution'] })],
        errors: [{ question_key: 'q1', code: 'exclusive_pollution' }],
      }))
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await openQuestion(user, /第 1 题/)
    const input = screen.getByLabelText('题号')
    await user.clear(input)
    await user.type(input, '2')
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(requested).toBe(true))

    await user.clear(input)
    await user.type(input, '3')
    release?.()

    expect(await screen.findByText(/保存期间的新修改已保留，需要再次保存/)).toBeInTheDocument()
    expect(screen.getByLabelText('题号')).toHaveValue('3')
    expect(screen.getByText(/还有 1 处待修/)).toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
    expect(calls.confirms).toEqual([])
  })

  it('已确认的裁剪只读，重开必须明确确认且不自动开始识别', async () => {
    const calls = serve(regionV2Detail({
      status: 'running', confirmed_revision: 1,
      bundle_confirmation: { active: true, confirmed_revision: 1, questions: { q1: { bundle_hash: BUNDLE_HASH, region_revision: 1 } } },
    }))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)

    expect(await screen.findByText(/该裁剪已确认或正在处理/)).toBeInTheDocument()
    await openQuestion(user, /第 1 题/)
    expect(screen.getByLabelText('题号')).toBeDisabled()
    expect(markButton()).toBeDisabled()
    expect(calls.reopens).toEqual([])

    await user.click(screen.getByRole('button', { name: '重开裁剪' }))
    expect(calls.reopens).toEqual([])
    expect(screen.getByText('重开裁剪？')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '确认重开裁剪' }))

    await waitFor(() => expect(calls.reopens).toEqual([{ expected_revision: 1 }]))
    expect(await screen.findByText(/已重开为修订 v2/)).toBeInTheDocument()
    expect(screen.getByLabelText('题号')).toBeEnabled()
    expect(calls.confirms).toEqual([])
  })

  it.each([
    [409, 'VERSION_CONFLICT', '裁剪清单不是最新修订', /已变化，请显式刷新/],
    [422, 'VALIDATION_ERROR', '已正式发布或已建立正式关联的候选不能重开裁剪，请显式重新处理', /已正式发布或已建立正式关联的候选不能重开裁剪/],
  ])('重开失败 %s 时保留当前只读修订且不偷偷重跑', async (status, code, message, expected) => {
    const calls = serve(regionV2Detail({ status: 'succeeded', confirmed_revision: 1 }))
    server.use(http.post(`${BASE}/imports/v2-job/regions/reopen`, () => HttpResponse.json({ error: { code, message } }, { status: Number(status) })))
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await user.click(screen.getByRole('button', { name: '重开裁剪' }))
    await user.click(screen.getByRole('button', { name: '确认重开裁剪' }))

    expect(await screen.findByText(expected)).toBeInTheDocument()
    await openQuestion(user, /第 1 题/)
    expect(screen.getByLabelText('题号')).toBeDisabled()
    expect(calls.confirms).toEqual([])
  })

  it('切换原页会 abort 旧请求，卸载时 revoke 已创建的 blob', async () => {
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
    await viewMaterial()
    const oldSignal = get.mock.calls.find(([path]) => path === '/imports/v2-job/pages/1/preview')?.[1]?.signal
    expect(oldSignal?.aborted).toBe(false)

    await user.click(pageButton(2))
    await screen.findByRole('img', { name: '第 2 页原页' })

    expect(oldSignal?.aborted).toBe(true)
    release?.()
    view.unmount()
    expect(revoked).toEqual(expect.arrayContaining(created))
  })

  it('刷新保留几何未变的核对，服务端改了某一页几何时只让那一页重新核对', async () => {
    const calls = serve()
    const user = userEvent.setup()
    render(<CropReviewJob jobId="v2-job" />)
    await screen.findByRole('heading', { name: '第一次裁剪审核' })
    await viewMaterial()
    await reviewPage(user, 1)
    await reviewPage(user, 2)
    await waitFor(() => expect(confirmButton()).toBeEnabled())

    await user.click(screen.getByRole('button', { name: '刷新' }))
    expect(pageButton(1)).toHaveTextContent('✓')
    expect(pageButton(2)).toHaveTextContent('✓')
    expect(confirmButton()).toBeEnabled()
    expect(calls.saves).toEqual([])
    expect(calls.confirms).toEqual([])

    server.use(http.get(`${BASE}/imports/v2-job/regions`, () => HttpResponse.json(regionV2Detail({
      questions: [v2Question({ parts: [v2Part({ rect: [50, 60, 400, 300] })] })],
    }))))
    await user.click(screen.getByRole('button', { name: '刷新' }))

    await waitFor(() => expect(pageButton(1)).not.toHaveTextContent('✓'))
    expect(pageButton(2)).toHaveTextContent('✓')
    expect(screen.getByText(/已核对 1\/2 页/)).toBeInTheDocument()
    expect(confirmButton()).toBeDisabled()
  })
})

it.each([
  { version: 'confirmed-block-fields-v2', button: '确认裁剪并组装题目字段', notice: /按有效块角色与原文组装题目字段，不调用逐题字段 LLM/ },
  { version: 'confirmed-spans-v1', button: '确认裁剪并开始整卷结果复用', notice: /进入整卷结果复用与文本结构化；无法复用的题自动单题重解析一次/ },
])('复用任务 $version 按冻结版本展示确认操作，仍须裁剪确认', async ({ version, button, notice }) => {
  const calls = serve(regionV2Detail({
    reuse_policy: 'whole-mineru-reuse-v1', reuse_extraction_version: version, recognition_mode: 'mineru_llm',
  }))
  const user = userEvent.setup()
  render(<CropReviewJob jobId="v2-job" />)
  const confirm = await screen.findByRole('button', { name: button })
  expect(confirm).toBeDisabled()
  await viewMaterial()
  await reviewPage(user, 1)
  await reviewPage(user, 2)
  expect(confirm).toBeEnabled()
  await user.click(confirm)
  await waitFor(() => expect(calls.confirms).toHaveLength(1))
  expect(await screen.findByText(notice)).toBeInTheDocument()
  expect(screen.queryByText(/按任务审核方式/)).not.toBeInTheDocument()
  expect(screen.queryByText(/已确认裁剪，进入视觉精识别/)).not.toBeInTheDocument()
})
