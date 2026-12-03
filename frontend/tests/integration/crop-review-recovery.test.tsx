// 模块职责：前端自动化测试（frontend/tests/integration/crop-review-recovery.test.tsx）。
/**
 * 模块职责：验收「人工接管裁剪」入口与恢复草稿的阶段提示：
 * 只对服务端明确给出可用来源快照的失败任务出现；提交只带该快照、不重试失败阶段；
 * 恢复响应不匹配时失败关闭且不跳转；待补录阶段指向待补录题目而不是自动审核。
 */

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { ImportActions } from '@/features/imports/ImportActions'
import { MineruRegionReview } from '@/features/imports/crop-review/MineruRegionReview'
import type { ImportJobDto, RegionDetailV2Dto, RegionQuestionV2Dto } from '@/lib/api'
import { usePolling } from '@/lib/hooks/usePolling'
import { BUNDLE_HASH, EVIDENCE_HASH, regionV2Detail, v2Question } from '../fixtures/region-review-v2'
import { server } from '../msw/server'

vi.mock('@/lib/hooks/usePolling', () => ({ usePolling: vi.fn() }))

const BASE = 'http://localhost:3000/api/v1'
const SHA = 'ab'.repeat(32)
const RECOVER_BUTTON = '人工接管裁剪（不调用模型）'

function job(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'import-9',
    batch_id: 'batch-9',
    paper_id: 'paper-9',
    paper_title: '失败任务',
    source: 'local_upload',
    status: 'failed',
    stage: 'locating_questions',
    progress: 0.3,
    error_code: 'REGION_LABELS_INVALID',
    created_at: '2026-10-25T00:00:00Z',
    started_at: '2026-10-25T00:01:00Z',
    finished_at: '2026-10-25T00:05:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    pipeline_version: 'mineru-region-v1',
    ...over,
  }
}

const recoverable = job({
  workflow: { phase: 'crop_review', manual_content_required: false },
  crop_recovery: {
    available: true,
    reason_code: 'REGION_LABELS_INVALID',
    expected_source_sha256: SHA,
    expected_revision: null,
    expected_evidence_hash: null,
  },
})

const posted: Array<Record<string, unknown>> = []

beforeEach(() => {
  vi.mocked(usePolling).mockClear()
  posted.length = 0
  server.use(
    http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [recoverable], total: 1, page: 1, page_size: 20 })),
    http.get(`${BASE}/imports/:jobId`, () => HttpResponse.json(recoverable)),
    http.get(`${BASE}/imports/:jobId/pages/:page/preview`, () => new HttpResponse('png', { headers: { 'content-type': 'image/png' } })),
    http.get(`${BASE}/imports/:jobId/regions/:question/preview`, () => new HttpResponse('png', { headers: { 'content-type': 'image/png' } })),
  )
})

function draftResponse(over: Record<string, unknown> = {}) {
  return {
    job_id: 'import-9',
    revision: 1,
    recovery: { schema_version: 'crop-review-draft-v1', policy: 'pdf-draft-v1' },
    ...over,
  }
}

describe('人工接管裁剪入口', () => {
  it('只有服务端给出可用来源快照时才出现', () => {
    const base = job() as unknown as ImportJobDto
    const { rerender } = render(
      <ImportActions job={base} admin={false} busyAction={null} onAction={vi.fn()} />,
    )
    expect(screen.queryByRole('button', { name: RECOVER_BUTTON })).not.toBeInTheDocument()

    rerender(
      <ImportActions
        job={{ ...base, crop_recovery: { available: true, reason_code: null, expected_source_sha256: null, expected_revision: null, expected_evidence_hash: null } }}
        admin={false}
        busyAction={null}
        onAction={vi.fn()}
      />,
    )
    expect(screen.queryByRole('button', { name: RECOVER_BUTTON })).not.toBeInTheDocument()

    rerender(
      <ImportActions
        job={{ ...base, crop_recovery: { available: true, reason_code: 'REGION_LABELS_INVALID', expected_source_sha256: SHA, expected_revision: null, expected_evidence_hash: null } }}
        admin={false}
        busyAction={null}
        onAction={vi.fn()}
      />,
    )
    expect(screen.getByRole('button', { name: RECOVER_BUTTON })).toBeVisible()
  })

  it('提交只带当前来源快照，成功进入裁剪草稿且不重试失败阶段', async () => {
    server.use(
      http.post(`${BASE}/imports/:jobId/regions/recover`, async ({ request }) => {
        posted.push((await request.json()) as Record<string, unknown>)
        return HttpResponse.json(draftResponse())
      }),
    )
    const user = userEvent.setup()
    render(<ImportCenter initialJobId="import-9" />)

    await screen.findByRole('button', { name: '收起试卷 失败任务 的任务详情' })
    await user.click(screen.getByRole('button', { name: RECOVER_BUTTON }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/不重试失败阶段、不调用模型/)).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: RECOVER_BUTTON }))

    await waitFor(() => expect(posted).toHaveLength(1))
    expect(posted[0]).toEqual({
      operation_id: expect.any(String),
      expected_source_sha256: SHA,
      expected_revision: null,
      expected_evidence_hash: null,
    })
    await waitFor(() => expect(window.location.pathname).toBe('/imports/crop-review'))
    expect(new URLSearchParams(window.location.search).get('job')).toBe('import-9')
  })

  it('恢复响应与当前任务不匹配时失败关闭且不跳转', async () => {
    server.use(
      http.post(`${BASE}/imports/:jobId/regions/recover`, async ({ request }) => {
        posted.push((await request.json()) as Record<string, unknown>)
        return HttpResponse.json(draftResponse({ job_id: 'import-other' }))
      }),
    )
    const user = userEvent.setup()
    render(<ImportCenter initialJobId="import-9" />)

    await screen.findByRole('button', { name: '收起试卷 失败任务 的任务详情' })
    await user.click(screen.getByRole('button', { name: RECOVER_BUTTON }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: RECOVER_BUTTON }))

    // 失败关闭：不跳转、留在当前页并给出可见错误；具体原因由 toErrorView 统一提示。
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(window.location.pathname).not.toBe('/imports/crop-review')
    expect(screen.queryByRole('button', { name: '收起试卷 失败任务 的任务详情' })).toBeVisible()
  })
})

describe('恢复草稿阶段提示', () => {
  it('待补录阶段指向待补录题目并说明确认裁片不等于文字已识别', async () => {
    const manual = job({
      status: 'awaiting_region_review',
      workflow: { phase: 'manual_content_required', manual_content_required: true },
    })
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [manual], total: 1, page: 1, page_size: 20 })),
      http.get(`${BASE}/imports/:jobId`, () => HttpResponse.json(manual)),
    )
    render(<ImportCenter initialJobId="import-9" />)

    expect(await screen.findByText(/确认裁片不代表文字已识别/)).toBeVisible()
    const link = screen.getByRole('link', { name: '打开待补录题目' })
    expect(link).toHaveAttribute('href', '/reviews?paper=paper-9')
    expect(screen.queryByRole('link', { name: '去审核' })).not.toBeInTheDocument()
  })

  it('旧响应没有 workflow 时保持原有裁剪校对入口', async () => {
    const legacy = job({ status: 'awaiting_region_review', workflow: undefined, crop_recovery: undefined })
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [legacy], total: 1, page: 1, page_size: 20 })),
      http.get(`${BASE}/imports/:jobId`, () => HttpResponse.json(legacy)),
    )
    render(<ImportCenter initialJobId="import-9" />)

    expect(await screen.findByRole('link', { name: '打开裁剪校对' })).toBeVisible()
    expect(screen.queryByRole('button', { name: RECOVER_BUTTON })).not.toBeInTheDocument()
  })
})

describe('恢复草稿的裁剪校对界面', () => {
  const recovery = {
    schema_version: 'crop-review-draft-v1' as const,
    policy: 'pdf-draft-v1' as const,
    source_mode: 'pdf_only' as const,
    reason_code: 'REGION_LAYOUT_TOO_LARGE',
    operation_id: 'op-1',
    source_sha256: SHA,
    requires_manual_confirmation: true as const,
    manual_content_required: true as const,
    issues: [{ code: 'block_unassigned', severity: 'warning' as const, block_id: 'b1' }],
    unassigned_block_ids: ['b1'],
    conflicting_block_ids: ['footer'],
  }
  const CONFIRM_DRAFT = '确认裁片并生成待补录草稿'

  it('显式列出未分配与冲突来源块并阻止确认', () => {
    render(<MineruRegionReview initialDetail={regionV2Detail({ recovery })} />)
    const panel = screen.getByRole('region', { name: '恢复待处置来源' })
    expect(within(panel).getAllByText(/b1/).length).toBeGreaterThan(0)
    expect(within(panel).getAllByText(/footer/).length).toBeGreaterThan(0)
    expect(screen.getByText('2 个未分配或冲突来源块需明确归属或排除，并保存')).toBeVisible()
    expect(screen.getByRole('button', { name: CONFIRM_DRAFT })).toBeDisabled()
  })

  it('未知恢复草稿版本时失败关闭，不允许编辑或确认', () => {
    render(<MineruRegionReview initialDetail={regionV2Detail({ recovery: { ...recovery, schema_version: 'crop-review-draft-v2' as never } })} />)
    expect(screen.getByRole('alert')).toHaveTextContent('恢复来源版本不受支持，不能编辑或确认')
    expect(screen.queryByRole('button', { name: CONFIRM_DRAFT })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重开裁剪' })).toBeVisible()
  })

  it('待补录阶段只读并给出待补录题目入口', async () => {
    server.use(http.get(`${BASE}/imports/:jobId`, () => HttpResponse.json({ id: 'v2-job', paper_id: 'paper-9' })))
    render(<MineruRegionReview initialDetail={regionV2Detail({
      revision: 2, confirmed_revision: 1, recovery,
      workflow: { phase: 'manual_content_required', manual_content_required: true },
    })} />)
    const link = await screen.findByRole('link', { name: '打开待补录题目' })
    expect(link).toHaveAttribute('href', '/reviews?paper=paper-9')
    expect(screen.getByText('确认裁片不代表文字已识别。不会自动调用模型、生成答案或批准；确认后进入待补录逐题草稿。')).toBeVisible()
    expect(screen.getByText('裁片已确认，等待人工补录或审核；不会继续自动识别。')).toBeVisible()
    expect(screen.queryByRole('button', { name: CONFIRM_DRAFT })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重开裁剪' })).toBeVisible()
  })
})

describe('恢复草稿的真实画布操作', () => {
  const recovery = {
    schema_version: 'crop-review-draft-v1' as const,
    policy: 'pdf-draft-v1' as const,
    source_mode: 'pdf_only' as const,
    reason_code: 'REGION_LABELS_INVALID',
    operation_id: 'op-1',
    source_sha256: SHA,
    requires_manual_confirmation: true as const,
    manual_content_required: true as const,
    issues: [],
    unassigned_block_ids: [],
    conflicting_block_ids: [],
  }
  const capabilities = { create_question: true, draw_regions: true, assign_blocks: false, confirm: true, manual_content: true }
  const CONFIRM_DRAFT = '确认裁片并生成待补录草稿'
  const CANVAS = '第 1 页原页裁剪画布'

  function png() {
    return new HttpResponse('png', { headers: { 'content-type': 'image/png' } })
  }
  function decoded(element: HTMLElement, width = 600, height = 800) {
    Object.defineProperty(element, 'naturalWidth', { configurable: true, value: width })
    Object.defineProperty(element, 'naturalHeight', { configurable: true, value: height })
    fireEvent.load(element)
  }
  function layout(surface: HTMLElement, width = 600, height = 400) {
    const rect = { left: 0, top: 0, width, height, right: width, bottom: height, x: 0, y: 0, toJSON: () => ({}) }
    surface.getBoundingClientRect = () => rect as DOMRect
  }
  async function drag(surface: HTMLElement) {
    fireEvent.pointerDown(surface, { button: 0, clientX: 60, clientY: 40, pointerId: 1 })
    fireEvent.pointerMove(surface, { clientX: 300, clientY: 200, pointerId: 1 })
    fireEvent.pointerUp(surface, { clientX: 300, clientY: 200, pointerId: 1 })
  }

  function emptyDraft(pages = [1]) {
    return regionV2Detail({
      recovery, capabilities, questions: [], shared_materials: [], draft_bundle_hashes: {},
      manual_regions: [], block_overrides: [], blocks: [],
      coverage_pages: pages, page_count: pages.length,
      pages: pages.map((page_no) => ({ page_no, width: 600, height: 800 })),
    })
  }

  function serveDraft(initial: ReturnType<typeof emptyDraft>, confirmed: unknown[] = []) {
    let current = initial
    server.use(
      http.get(`${BASE}/imports/v2-job/regions`, () => HttpResponse.json(current)),
      http.get(`${BASE}/imports/v2-job/pages/:page/preview`, () => png()),
      http.get(`${BASE}/imports/v2-job/regions/:question/preview`, () => png()),
      http.put(`${BASE}/imports/v2-job/regions`, async ({ request }) => {
        const body = await request.json() as {
          manifest: { questions: Array<Partial<RegionQuestionV2Dto> & { question_key: string }>; manual_regions?: RegionDetailV2Dto['manual_regions'] }
        }
        const questions = body.manifest.questions.map((question) => ({
          ...v2Question(), ...question, valid: true, errors: [], warnings: [], reviewed: false,
          preview_urls: [], draft_bundle_hash: BUNDLE_HASH,
        }))
        current = {
          ...current, revision: current.revision + 1, questions,
          manual_regions: body.manifest.manual_regions ?? [],
          draft_bundle_hashes: Object.fromEntries(questions.map((question) => [question.question_key, BUNDLE_HASH])),
        }
        return HttpResponse.json(current)
      }),
      http.post(`${BASE}/imports/v2-job/regions/confirm`, async ({ request }) => {
        confirmed.push(await request.json())
        return HttpResponse.json({
          confirmed: true, dispatched: false, revision: current.revision, evidence_hash: EVIDENCE_HASH,
          workflow: { phase: 'manual_content_required', manual_content_required: true }, candidate_count: current.questions.length,
        })
      }),
    )
    return { confirmed }
  }

  it('空草稿可新建题目并在原页拖框，保存核对后确认生成待补录草稿', async () => {
    const { confirmed } = serveDraft(emptyDraft())
    const user = userEvent.setup()
    render(<MineruRegionReview initialDetail={emptyDraft()} />)
    expect(screen.getByText(/当前没有题组/)).toBeVisible()
    expect(screen.getByRole('button', { name: CONFIRM_DRAFT })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: '新建题目' }))
    const surface = screen.getByRole('application', { name: CANVAS })
    decoded(await screen.findByRole('img', { name: '第 1 页原页' }))
    layout(surface)
    await drag(surface)
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    const row = await screen.findByRole('button', { name: /题 manualq1/ })
    await user.click(row)
    decoded(await screen.findByRole('img', { name: '题 manualq1 裁剪预览 manual-p1' }))
    await user.click(screen.getByRole('button', { name: '本页没问题，下一页' }))
    await waitFor(() => expect(screen.getByRole('button', { name: CONFIRM_DRAFT })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: CONFIRM_DRAFT }))
    await waitFor(() => expect(confirmed).toHaveLength(1))
    expect(confirmed[0]).toMatchObject({
      confirmation_mode: 'individual', page_reviewed: [1], evidence_hash: EVIDENCE_HASH,
      accepted_warnings: [], bundle_hashes: { manualq1: BUNDLE_HASH },
    })
    expect(await screen.findByText(/裁片已确认，已生成 1 道待补录草稿/)).toBeVisible()
  })

  it('同一题可在第二页继续补框并一次保存两个片段', async () => {
    serveDraft(emptyDraft([1, 2]))
    const user = userEvent.setup()
    render(<MineruRegionReview initialDetail={emptyDraft([1, 2])} />)

    await user.click(screen.getByRole('button', { name: '新建题目' }))
    decoded(await screen.findByRole('img', { name: '第 1 页原页' }))
    layout(screen.getByRole('application', { name: CANVAS }))
    await drag(screen.getByRole('application', { name: CANVAS }))

    await user.click(screen.getByRole('button', { name: '第 2 页' }))
    decoded(await screen.findByRole('img', { name: '第 2 页原页' }))
    layout(screen.getByRole('application', { name: '第 2 页原页裁剪画布' }))
    await drag(screen.getByRole('application', { name: '第 2 页原页裁剪画布' }))

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await user.click(await screen.findByRole('button', { name: /题 manualq1/ }))
    const parts = screen.getAllByRole('img', { name: /题 manualq1 裁剪预览/ })
    expect(parts).toHaveLength(2)
    expect(screen.getByText('2 个片段')).toBeVisible()
  })

  it('把冲突块显式排除并保存后不再阻止确认', async () => {
    const conflicted = regionV2Detail({
      recovery: { ...recovery, issues: [], unassigned_block_ids: ['b1'], conflicting_block_ids: ['footer'] },
      capabilities: { ...capabilities, assign_blocks: true },
      questions: [v2Question()],
    })
    server.use(
      http.get(`${BASE}/imports/v2-job/regions`, () => HttpResponse.json(conflicted)),
      http.get(`${BASE}/imports/v2-job/pages/:page/preview`, () => png()),
      http.get(`${BASE}/imports/v2-job/regions/:question/preview`, () => png()),
      http.put(`${BASE}/imports/v2-job/regions`, async ({ request }) => {
        const body = await request.json() as { manifest: { block_overrides: Array<{ block_id: string; owner_type?: string }> } }
        expect(body.manifest.block_overrides).toEqual(expect.arrayContaining([
          expect.objectContaining({ block_id: 'footer', owner_type: 'excluded' }),
          expect.objectContaining({ block_id: 'b1', owner_type: 'question' }),
        ]))
        return HttpResponse.json({
          ...conflicted, revision: conflicted.revision + 1,
          recovery: { ...recovery, issues: [], unassigned_block_ids: [], conflicting_block_ids: [] },
        })
      }),
    )
    const user = userEvent.setup()
    render(<MineruRegionReview initialDetail={conflicted} />)
    expect(screen.getByText('2 个未分配或冲突来源块需明确归属或排除，并保存')).toBeVisible()
    expect(screen.getByRole('button', { name: CONFIRM_DRAFT })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: '未分配 b1 · 第 1 页 · 处置' }))
    await user.selectOptions(await screen.findByLabelText('块 b1 归属'), 'question:q1')
    await user.click(screen.getByRole('button', { name: '冲突 footer · 第 2 页 · 处置' }))
    await user.selectOptions(await screen.findByLabelText('块 footer 归属'), 'excluded')
    await user.type(screen.getByLabelText('块 footer 覆盖理由'), '页脚，不属于任何题')
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(screen.queryByText('2 个未分配或冲突来源块需明确归属或排除，并保存')).not.toBeInTheDocument())
    expect(screen.queryByRole('region', { name: '恢复待处置来源' })).not.toBeInTheDocument()
  })
})
