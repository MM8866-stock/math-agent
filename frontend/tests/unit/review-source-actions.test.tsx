import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SourceComparisonPartDto } from '@/lib/api'
import { MATH_SEGMENT_HINT } from '@/features/reviews/MathSegmentedEditor'
import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import { reviewTokens, sourceJobId } from '@/features/reviews/sourceReview'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BUNDLE = 'a'.repeat(64)
const CONTENT = 'b'.repeat(64)
const NEXT = 'c'.repeat(64)
const CROP = '裁剪范围超出已确认片段，请回到第一次裁剪审核重开。当前页不会修改原确认包。'
/** 确认材料里的裁剪任务 id：后端给的是规范 UUID，不是示例串。 */
const JOB = '3f1a6c2e-5b47-4c9d-9f0a-1c2d3e4f5a6b'
const OTHER_JOB = '9c8b7a65-4d3e-42f1-8a09-7b6c5d4e3f21'

function candidate(overrides: Record<string, unknown> = {}) {
  return {
    id: 'candidate-1',
    status: 'review_required',
    question_type: 'choice',
    stem_text: '已知集合 A…',
    options_json: ['1', '2'],
    answer_text: 'A',
    solution_text: '解析正文',
    formulas: null,
    figures: [],
    content_fingerprint: 'd'.repeat(64),
    embedding_status: 'ready',
    version: 1,
    hard_gate_failed: true,
    duplicate_of_question_id: null,
    question_no: '12',
    page_range: { start: 1, end: 1 },
    markdown_span: { start: 0, end: 20 },
    block_ids: ['block-1'],
    split_evidence: { problems: [] },
    duplicate_evidence: null,
    bundle_hash: BUNDLE,
    content_hash: CONTENT,
    ...overrides,
  }
}

function reviewContext(overrides: Record<string, unknown> = {}) {
  return {
    candidate: candidate(overrides),
    paper: { id: 'paper-1', paper_title: '2026年徐汇期末', standard_file_id: null },
    formal_question: null,
    source: { page_range: { start: 1, end: 1 }, markdown_span: { start: 0, end: 20 }, block_ids: ['block-1'] },
    relation_id: null,
  }
}

function comparison(contentHash = CONTENT) {
  return {
    candidate_id: 'candidate-1',
    version: contentHash === NEXT ? 2 : 1,
    question_key: 'q0001',
    bundle_hash: BUNDLE,
    content_hash: contentHash,
    input_fingerprint: 'f'.repeat(64),
    region_revision: 4,
    bound_region_revision: 4,
    crop_pdf_path: '/api/v1/question-candidates/candidate-1/source-materials/pdf',
    crop_pdf_sha256: 'e'.repeat(64),
    parts: [
      {
        part_id: 'stem-1',
        role: 'question',
        page_no: 2,
        rect: [10, 20, 400, 300],
        image_sha256: '1'.repeat(64),
        image_path: '/api/v1/question-candidates/candidate-1/source-materials/parts/stem-1',
        page_preview_path: `/api/v1/imports/${JOB}/pages/2/preview`,
      },
    ],
    field_refs: { stem_markdown: ['stem-1'], answer: [], solution: [] },
    figure_assets: [],
    answer_state: 'source_absent',
    solution_state: 'not_selected',
  }
}

/**
 * 造一段确认片段。
 *
 * 参数:
 * partId: 片段 id。
 * pageNo: 片段所在原页。
 * pagePreviewPath: 受控原页预览路径；后端只在有原页时才给这个字段，所以可以缺席。
 *
 * 返回:
 * 确认包 parts 里的一段。
 */
function previewPart(partId: string, pageNo: number, pagePreviewPath?: string): SourceComparisonPartDto {
  const part: SourceComparisonPartDto = {
    part_id: partId,
    role: 'question',
    page_no: pageNo,
    rect: [10, 20, 400, 300],
    image_sha256: '1'.repeat(64),
    image_path: `/api/v1/question-candidates/candidate-1/source-materials/parts/${partId}`,
  }
  if (pagePreviewPath !== undefined) part.page_preview_path = pagePreviewPath
  return part
}


/** 在确认片段内框一块范围并提交补图。 */
async function submitSupplement(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText('补图左边界'), '20')
  await user.type(screen.getByLabelText('补图上边界'), '30')
  await user.type(screen.getByLabelText('补图右边界'), '100')
  await user.type(screen.getByLabelText('补图下边界'), '80')
  await user.type(screen.getByLabelText('补图理由'), '补漏掉的图')
  await user.click(screen.getByRole('button', { name: '提交补图' }))
}

/** 让测试环境表现得像"浏览器确认这张图解不出来"，单题和批量走同一条解码门禁。 */
function installFailedImageDecode() {
  Object.defineProperty(window.Image.prototype, 'decode', {
    configurable: true,
    value: () => Promise.reject(new Error('image decode failed')),
  })
}

function restoreImageDecode() {
  delete (window.Image.prototype as { decode?: unknown }).decode
}
describe('第二次审核动作', () => {
  let contentHash = CONTENT
  const calls: Array<{ method: string; url: string; body: unknown }> = []

  beforeEach(() => {
    contentHash = CONTENT
    calls.length = 0
    if (typeof URL.createObjectURL !== 'function') URL.createObjectURL = () => ''
    if (typeof URL.revokeObjectURL !== 'function') URL.revokeObjectURL = () => {}
    let serial = 0
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:review-${serial++}`)
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    server.use(
      http.get(`${BASE}/reviews`, () => HttpResponse.json({
        items: [{
          id: 'candidate-1',
          review_route: 'required',
          status: 'review_required',
          question_type: 'choice',
          stem_text: '已知集合 A…',
          question_no: '12',
          paper_id: 'paper-1',
          paper_title: '2026年徐汇期末',
          question_id: null,
          quality_status: null,
          version: 1,
        }],
        total: 1,
        page: 1,
        page_size: 20,
      })),
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ content_hash: contentHash, version: contentHash === NEXT ? 2 : 1 }))),
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison(contentHash))),
      http.get(`${BASE}/question-candidates/:id/source-materials/pdf`, () => new HttpResponse(new Blob(['pdf']))),
      http.get(`${BASE}/question-candidates/:id/source-materials/parts/:partId`, () => new HttpResponse(new Blob(['png']))),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, () => new HttpResponse(new Blob(['page']))),
      http.post(`${BASE}/question-candidates/:id/approve`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json({ id: 'question-1', question_number: 12, question_type: 'choice', stem_text: '已知集合 A…', options_json: null, answer_text: null, solution_text: null, quality_status: 'active', version: 1 })
      }),
      http.post(`${BASE}/question-candidates/:id/reject`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json(candidate())
      }),
      http.post(`${BASE}/question-candidates/:id/link-duplicate`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json(candidate())
      }),
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        const body = await request.json() as { stem_text?: string; version?: number }
        calls.push({ method: 'PATCH', url: request.url, body })
        contentHash = NEXT
        return HttpResponse.json(candidate({ version: (body.version ?? 1) + 1, stem_text: body.stem_text, content_hash: NEXT }))
      }),
      http.post(`${BASE}/question-candidates/:id/figures`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        contentHash = NEXT
        return HttpResponse.json({
          artifact_id: 'artifact-1',
          path: '/api/v1/question-candidates/candidate-1/figures/artifact-1',
          sha256: '9'.repeat(64),
          content_hash: NEXT,
          bundle_hash: BUNDLE,
          version: 2,
        })
      }),
      http.post(`${BASE}/reviews/batch`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json({ action: 'approve', processed: 1 })
      }),
    )
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('区分摘要齐全、缺失和历史题目', () => {
    expect(reviewTokens({ bundle_hash: BUNDLE, content_hash: CONTENT })).toEqual({ kind: 'confirmed', bundleHash: BUNDLE, contentHash: CONTENT })
    expect(reviewTokens({})).toEqual({ kind: 'legacy' })
    expect(reviewTokens({ bundle_hash: BUNDLE, content_hash: null })).toEqual({ kind: 'incomplete' })
  })

  it('新版批准提交当前展示的版本和两份摘要，并标明尚未正式入库', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    expect(await screen.findByText('答案：原卷没有')).toBeVisible()
    expect(screen.getByText('解析：未纳入')).toBeVisible()
    expect(screen.getByRole('note')).toHaveTextContent('还没有正式入库')
    expect(screen.getByRole('note')).toHaveTextContent('模型没有自动校对完成')
    const approve = await screen.findByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)

    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(true))
    const body = calls.find((call) => call.url.endsWith('/approve'))?.body as Record<string, unknown>
    expect(body).toMatchObject({ version: 1, bundle_hash: BUNDLE, content_hash: CONTENT })
    expect(calls.some((call) => call.method === 'PATCH')).toBe(false)
  })

  it('未保存编辑不能批准；保存后沿用新内容摘要并保留编辑', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    const stem = await screen.findByLabelText('题干')
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
    await user.type(stem, '已改')

    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
    expect(screen.getByText(/还有未保存的修改，不能批准/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(screen.getByLabelText('题干')).toHaveValue('已知集合 A…已改'))
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '通过并保存' }))

    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(true))
    const patch = calls.find((call) => call.method === 'PATCH')?.body as Record<string, unknown>
    const approved = calls.find((call) => call.url.endsWith('/approve'))?.body as Record<string, unknown>
    expect(patch.version).toBe(1)
    expect(approved).toMatchObject({ version: 2, bundle_hash: BUNDLE, content_hash: NEXT })
    expect(approved.content_hash).not.toBe(CONTENT)
  })

  it('批准遇到 409 时提示刷新冲突，遇到 403 时不假装成功', async () => {
    const user = userEvent.setup()
    server.use(
      http.post(`${BASE}/question-candidates/:id/approve`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: 'Question candidate content hash conflict' } }, { status: 409 })
      }),
    )
    render(<ReviewWorkbench />)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '通过并保存' }))

    expect(await screen.findByText('候选题已被其他操作更新')).toBeVisible()
    expect(calls.filter((call) => call.url.endsWith('/approve'))).toHaveLength(1)

    server.use(
      http.post(`${BASE}/question-candidates/:id/approve`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json({ error: { code: 'PERMISSION_DENIED', message: 'denied' } }, { status: 403 })
      }),
    )
    render(<ReviewWorkbench />)
    await waitFor(() => expect(screen.getAllByRole('button', { name: '通过并保存' })[1]).toBeEnabled())
    await user.click(screen.getAllByRole('button', { name: '通过并保存' })[1])

    expect(await screen.findByText('当前账号没有执行此操作的权限。')).toBeVisible()
    expect(screen.getAllByLabelText('题干')[1]).toHaveValue('已知集合 A…')
  })

  it('拒绝和重复关联也提交当前摘要', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/questions/target-question`, () => HttpResponse.json({
        id: 'target-question',
        question_number: 99,
        question_type: 'choice',
        stem_text: '真正的重复目标题',
        quality_status: 'active',
        subject: 'math',
        stage: null,
        grade: null,
        difficulty_score: null,
        difficulty_label: null,
        paper_count: 1,
        version: 1,
        created_at: '2026-07-12T00:00:00Z',
        updated_at: '2026-07-12T00:00:00Z',
      })),
    )
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '拒绝候选' }))
    await user.type(screen.getByLabelText('拒绝原因'), '原卷对不上')
    await user.click(screen.getByRole('button', { name: '确认拒绝' }))
    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/reject'))).toBe(true))
    expect(calls.find((call) => call.url.endsWith('/reject'))?.body).toMatchObject({
      version: 1,
      bundle_hash: BUNDLE,
      content_hash: CONTENT,
      reason: '原卷对不上',
    })

    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '关联相似题' }))
    await user.type(screen.getByLabelText('目标题目 UUID'), 'target-question')
    await user.click(screen.getByRole('button', { name: '查询题目' }))
    await user.click(await screen.findByRole('button', { name: '确认关联重复题' }))
    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/link-duplicate'))).toBe(true))
    expect(calls.find((call) => call.url.endsWith('/link-duplicate'))?.body).toMatchObject({
      version: 1,
      question_id: 'target-question',
      bundle_hash: BUNDLE,
      content_hash: CONTENT,
    })
  })

  it('补图只接受确认片段内的范围和理由，成功后改用新摘要', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await screen.findByRole('img', { name: '补图选框 stem-1' })
    await user.type(screen.getByLabelText('补图左边界'), '0')
    await user.type(screen.getByLabelText('补图上边界'), '0')
    await user.type(screen.getByLabelText('补图右边界'), '900')
    await user.type(screen.getByLabelText('补图下边界'), '900')
    await user.type(screen.getByLabelText('补图理由'), '补漏掉的图')
    await user.click(screen.getByRole('button', { name: '提交补图' }))

    expect(await screen.findByText(/请回到第一次裁剪审核重开/)).toBeVisible()
    expect(calls.some((call) => call.url.endsWith('/figures'))).toBe(false)

    await user.clear(screen.getByLabelText('补图左边界'))
    await user.clear(screen.getByLabelText('补图上边界'))
    await user.clear(screen.getByLabelText('补图右边界'))
    await user.clear(screen.getByLabelText('补图下边界'))
    await user.type(screen.getByLabelText('补图左边界'), '20')
    await user.type(screen.getByLabelText('补图上边界'), '30')
    await user.type(screen.getByLabelText('补图右边界'), '100')
    await user.type(screen.getByLabelText('补图下边界'), '80')
    await user.click(screen.getByRole('button', { name: '提交补图' }))

    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/figures'))).toBe(true))
    expect(calls.find((call) => call.url.endsWith('/figures'))?.body).toEqual({
      version: 1,
      source_part_id: 'stem-1',
      rect: [20, 30, 100, 80],
      reason: '补漏掉的图',
      bundle_hash: BUNDLE,
    })
    expect(await screen.findByText(/撤销了原来的批准信息/)).toBeVisible()
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '通过并保存' }))
    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(true))
    expect(calls.find((call) => call.url.endsWith('/approve'))?.body).toMatchObject({ version: 2, content_hash: NEXT, bundle_hash: BUNDLE })
  })

  it('服务器要求重开时不修改确认包', async () => {
    const user = userEvent.setup()
    server.use(
      http.post(`${BASE}/question-candidates/:id/figures`, () => HttpResponse.json({
        error: { code: 'VALIDATION_ERROR', message: 'crop exceeds', details: { reopen_crop: true } },
      }, { status: 400 })),
    )
    render(<ReviewWorkbench />)
    await screen.findByLabelText('补图左边界')
    await user.type(screen.getByLabelText('补图左边界'), '20')
    await user.type(screen.getByLabelText('补图上边界'), '30')
    await user.type(screen.getByLabelText('补图右边界'), '100')
    await user.type(screen.getByLabelText('补图下边界'), '80')
    await user.type(screen.getByLabelText('补图理由'), '想补图')
    await user.click(screen.getByRole('button', { name: '提交补图' }))
    expect(await screen.findByText(CROP)).toBeVisible()
    expect(screen.queryByText(/撤销了原来的批准信息/)).not.toBeInTheDocument()
  })

  it('补图没有权限时不假装成功', async () => {
    const user = userEvent.setup()
    server.use(
      http.post(`${BASE}/question-candidates/:id/figures`, () => HttpResponse.json({
        error: { code: 'PERMISSION_DENIED', message: 'denied' },
      }, { status: 403 })),
    )
    render(<ReviewWorkbench />)
    await screen.findByLabelText('补图左边界')
    await user.type(screen.getByLabelText('补图左边界'), '20')
    await user.type(screen.getByLabelText('补图上边界'), '30')
    await user.type(screen.getByLabelText('补图右边界'), '100')
    await user.type(screen.getByLabelText('补图下边界'), '80')
    await user.type(screen.getByLabelText('补图理由'), '想补图')
    await user.click(screen.getByRole('button', { name: '提交补图' }))
    expect(await screen.findByText('当前账号没有执行此操作的权限。')).toBeVisible()
    expect(screen.queryByText(/撤销了原来的批准信息/)).not.toBeInTheDocument()
  })

  it('未保存时不能补图，也不会覆盖编辑', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await user.type(await screen.findByLabelText('题干'), '先别丢')
    expect(screen.getByRole('button', { name: '提交补图' })).toBeDisabled()
    expect(screen.getByText(/请先保存，再补图/)).toBeVisible()
    expect(screen.getByLabelText('题干')).toHaveValue('已知集合 A…先别丢')
    expect(calls.some((call) => call.url.endsWith('/figures'))).toBe(false)
  })

  it('材料没加载完时不能批准', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison(NEXT))),
    )
    render(<ReviewWorkbench />)
    expect((await screen.findAllByText('确认材料与当前题目不一致，不能据此通过。')).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
  })

  it('历史题目仍用原来源对照，批准不带摘要', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ bundle_hash: null, content_hash: null }))),
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        const body = await request.json() as { stem_text?: string; version?: number }
        calls.push({ method: 'PATCH', url: request.url, body })
        return HttpResponse.json(candidate({
          version: (body.version ?? 1) + 1,
          stem_text: body.stem_text,
          bundle_hash: null,
          content_hash: null,
        }))
      }),
    )
    render(<ReviewWorkbench />)
    expect(await screen.findByLabelText('来源对照')).toBeVisible()
    expect(screen.queryByLabelText('确认材料对照')).not.toBeInTheDocument()
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
    await user.type(screen.getByLabelText('题干'), '旧题修改')
    await user.click(screen.getByRole('button', { name: '通过并保存' }))
    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(true))
    const approved = calls.find((call) => call.url.endsWith('/approve'))?.body as Record<string, unknown>
    expect(approved.version).toBe(2)
    expect(approved.bundle_hash).toBeUndefined()
    expect(approved.content_hash).toBeUndefined()
  })

  it('新版批量通过使用核对快照', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '选择题目 · 批量处理' }))
    await user.click(await screen.findByRole('checkbox', { name: /2026年徐汇期末/ }))
    await user.click(screen.getByRole('button', { name: '批量通过' }))

    expect(await screen.findByText(/不会自动改正文稿/)).toBeVisible()
    expect(screen.getByLabelText('批量核对快照')).toHaveTextContent(`材料 ${BUNDLE.slice(0, 12)}`)
    expect(screen.getByLabelText('批量核对快照')).toHaveTextContent(`内容 ${CONTENT.slice(0, 12)}`)
    await user.click(screen.getByRole('button', { name: '确认通过' }))
    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/reviews/batch'))).toBe(true))
    expect(calls.find((call) => call.url.endsWith('/reviews/batch'))?.body).toMatchObject({
      action: 'approve',
      items: [{ id: 'candidate-1', version: 1, bundle_hash: BUNDLE, content_hash: CONTENT }],
    })
  })

  it('核对时版本已经变化就改为逐题审核', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ version: 9 }))),
    )
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '选择题目 · 批量处理' }))
    await user.click(screen.getByRole('checkbox', { name: /2026年徐汇期末/ }))
    await user.click(screen.getByRole('button', { name: '批量通过' }))
    expect(await screen.findByText(/请逐题审核/)).toBeVisible()
    expect(screen.getByRole('button', { name: '确认通过' })).toBeDisabled()
    expect(calls.some((call) => call.url.endsWith('/reviews/batch'))).toBe(false)
  })

  it('展示稿选项为空时回退到新版存储选项和候选题干', async () => {
    const options = [
      { label: 'A', text: '$0$' },
      { label: 'B', text: String.raw`$\frac{35}{7}$` },
      { label: 'C', text: '$2$' },
      { label: 'D', text: '$3$' },
    ]
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
        ...reviewContext({ stem_text: '候选题干', options_json: { options } }),
        presentation: { markdown: '', stem_text: '', options: [], question_type: 'unknown' },
      })),
    )
    render(<ReviewWorkbench />)

    const editor = await screen.findByRole('region', { name: '候选题编辑' })
    const stem = within(editor).getByLabelText('题干')
    expect(stem).toHaveValue('候选题干')
    // 选项走分段编辑：公式渲染成 KaTeX，界面上不再有 $ 源码；用渲染出的公式原文核对回退结果。
    const optionMath = within(editor).getAllByLabelText(MATH_SEGMENT_HINT)
    expect(optionMath.map((row) => row.querySelector('annotation')?.textContent)).toEqual([
      '0',
      String.raw`\frac{35}{7}`,
      '2',
      '3',
    ])
    const optionFields = within(editor).getAllByRole('textbox').filter((field) => field !== stem)
    expect(optionFields).toHaveLength(4)
    expect(optionFields.map((field) => (field as HTMLTextAreaElement).value)).toEqual(['', '', '', ''])
  })

  it('含公式的候选题在编辑区里不再暴露 LaTeX 源码', async () => {
    const stem = String.raw`已知 $\vec{a}=(2,-1,3)$，$\vec{b}=(-1,4,-2)$，若 $\vec{a}$，$\vec{b}$ 不能构成空间的一个基底，则实数$\lambda$的值为（ ）．`
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({
        stem_text: stem,
        options_json: [String.raw`$0$`, String.raw`$\frac{35}{7}$`],
      }))),
    )
    render(<ReviewWorkbench />)

    const editor = await screen.findByRole('region', { name: '候选题编辑' })
    const fields = [...editor.querySelectorAll('textarea, input')].map((field) => (field as HTMLTextAreaElement).value)
    expect(fields.length).toBeGreaterThan(0)
    expect(fields.filter((value) => value.includes('$'))).toEqual([])
    // 题干按公式切成文本段和公式段：第一段是纯文本，公式渲染成 KaTeX。
    expect(within(editor).getAllByRole('textbox')[0]).toHaveValue('已知 ')
    expect(within(editor).getAllByLabelText(MATH_SEGMENT_HINT).length).toBeGreaterThanOrEqual(3)
    expect(editor.textContent).not.toContain('$')
  })

  it('展示稿与候选原值不同时先保存，再按保存后的版本和摘要批准', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
        ...reviewContext({ content_hash: contentHash, version: contentHash === NEXT ? 2 : 1 }),
        presentation: { markdown: '', stem_text: '已按来源原文整理的题干', options: ['1', '2'], question_type: 'choice' },
      })),
    )
    render(<ReviewWorkbench />)

    expect(await screen.findByText(/已按来源原文整理题干和选项/)).toBeVisible()
    expect(screen.getByLabelText('题干')).toHaveValue('已按来源原文整理的题干')
    const approve = screen.getByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)

    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(true))
    const patchIndex = calls.findIndex((call) => call.method === 'PATCH')
    const approveIndex = calls.findIndex((call) => call.url.endsWith('/approve'))
    expect(patchIndex).toBeGreaterThanOrEqual(0)
    expect(patchIndex).toBeLessThan(approveIndex)
    expect(calls[patchIndex]?.body).toMatchObject({ version: 1, stem_text: '已按来源原文整理的题干' })
    expect(calls[approveIndex]?.body).toMatchObject({ version: 2, bundle_hash: BUNDLE, content_hash: NEXT })
  })

  it('展示稿保存失败时不批准', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
        ...reviewContext(),
        presentation: { markdown: '', stem_text: '已按来源原文整理的题干', options: ['1', '2'], question_type: 'choice' },
      })),
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        calls.push({ method: 'PATCH', url: request.url, body: await request.json() })
        return HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'save failed' } }, { status: 500 })
      }),
    )
    render(<ReviewWorkbench />)

    const approve = await screen.findByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)

    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))
    await waitFor(() => expect(screen.getAllByRole('alert').length).toBeGreaterThan(0))
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
    expect(screen.getByLabelText('题干')).toHaveValue('已按来源原文整理的题干')
  })

  it('补图后刷新上下文失败时保持不可批准，也不拼接新旧数据', async () => {
    const user = userEvent.setup()
    let contexts = 0
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => {
        contexts += 1
        if (contexts === 1) return HttpResponse.json(reviewContext())
        return HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'reload failed' } }, { status: 500 })
      }),
    )
    render(<ReviewWorkbench />)

    await user.type(await screen.findByLabelText('补图左边界'), '20')
    await user.type(screen.getByLabelText('补图上边界'), '30')
    await user.type(screen.getByLabelText('补图右边界'), '100')
    await user.type(screen.getByLabelText('补图下边界'), '80')
    await user.type(screen.getByLabelText('补图理由'), '补漏掉的图')
    await user.click(screen.getByRole('button', { name: '提交补图' }))

    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/figures'))).toBe(true))
    expect(await screen.findByText(/新版本没有加载完成/)).toBeVisible()
    expect(screen.queryByText(/撤销了原来的批准信息/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '保存修改' })).toBeDisabled()
    expect(screen.getByText(`内容 ${CONTENT.slice(0, 12)}`)).toBeVisible()
    expect(screen.queryByText(`内容 ${NEXT.slice(0, 12)}`)).not.toBeInTheDocument()
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
  })

  it('材料加载失败时单题不能批准，批量预检也不能通过', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-materials/parts/:partId`, () => (
        HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: 'missing' } }, { status: 404 })
      )),
    )
    render(<ReviewWorkbench />)

    expect(await screen.findByText('确认材料没有加载完成，不能据此通过。')).toBeVisible()
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: '选择题目 · 批量处理' }))
    await user.click(await screen.findByRole('checkbox', { name: /2026年徐汇期末/ }))
    await user.click(screen.getByRole('button', { name: '批量通过' }))

    expect(await screen.findByText(/确认材料没有就绪/)).toBeVisible()
    expect(screen.getByRole('button', { name: '确认通过' })).toBeDisabled()
    expect(calls.some((call) => call.url.endsWith('/reviews/batch'))).toBe(false)
  })

  it('图片解码失败后不能批准，重新加载确认材料后恢复', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    const part = await screen.findByRole('img', { name: '片段 stem-1' })
    const approve = screen.getByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())

    fireEvent.error(part)

    expect((await screen.findAllByText('有片段图像没有解码成功，不能据此通过。')).length).toBeGreaterThan(0)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled())
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)

    await user.click(screen.getByRole('button', { name: '重新加载确认材料' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
  })

  it('补图后展示稿还没写回候选时，批准前必须先保存用户看到的展示稿', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
        ...reviewContext({ content_hash: contentHash, version: contentHash === NEXT ? 2 : 1 }),
        presentation: { markdown: '', stem_text: '已按来源原文整理的题干', options: ['1', '2'], question_type: 'choice' },
      })),
    )
    render(<ReviewWorkbench />)

    expect(await screen.findByText(/已按来源原文整理题干和选项/)).toBeVisible()
    await submitSupplement(user)
    expect(await screen.findByText(/撤销了原来的批准信息/)).toBeVisible()
    const approve = screen.getByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)

    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(true))
    const patchIndex = calls.findIndex((call) => call.method === 'PATCH')
    const approveIndex = calls.findIndex((call) => call.url.endsWith('/approve'))
    // 补图只改配图和摘要，没有写回正文；批准前必须先把用户看到的展示稿存成候选。
    expect(patchIndex).toBeGreaterThanOrEqual(0)
    expect(patchIndex).toBeLessThan(approveIndex)
    expect(calls[patchIndex]?.body).toMatchObject({ version: 2, stem_text: '已按来源原文整理的题干' })
    expect(calls[approveIndex]?.body).toMatchObject({ version: 3, bundle_hash: BUNDLE, content_hash: NEXT })
  })

  it('补图后展示稿保存失败时不批准，也不丢编辑', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
        ...reviewContext({ content_hash: contentHash, version: contentHash === NEXT ? 2 : 1 }),
        presentation: { markdown: '', stem_text: '已按来源原文整理的题干', options: ['1', '2'], question_type: 'choice' },
      })),
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        calls.push({ method: 'PATCH', url: request.url, body: await request.json() })
        return HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'save failed' } }, { status: 500 })
      }),
    )
    render(<ReviewWorkbench />)

    expect(await screen.findByText(/已按来源原文整理题干和选项/)).toBeVisible()
    await submitSupplement(user)
    expect(await screen.findByText(/撤销了原来的批准信息/)).toBeVisible()
    const approve = screen.getByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)

    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
    expect(screen.getByLabelText('题干')).toHaveValue('已按来源原文整理的题干')
    expect(screen.getAllByRole('alert').length).toBeGreaterThan(0)
  })

  it('补图后的候选资产按候选 figures 加载并显示', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({
        content_hash: contentHash,
        version: contentHash === NEXT ? 2 : 1,
        figures: contentHash === NEXT
          ? [{ artifact_id: 'artifact-1', path: '/api/v1/question-candidates/candidate-1/figures/artifact-1' }]
          : [],
      }))),
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, ({ request }) => {
        calls.push({ method: 'GET', url: request.url, body: null })
        return new HttpResponse(new Blob(['figure'], { type: 'image/png' }))
      }),
    )
    render(<ReviewWorkbench />)

    await submitSupplement(user)
    expect(await screen.findByText(/撤销了原来的批准信息/)).toBeVisible()

    // 补图资产不在确认包里，必须按候选当前 figures 的受控路径加载并显示。
    expect(await screen.findByText('候选补图 artifact-1 · 来源片段 未知')).toBeVisible()
    expect(calls.some((call) => call.url.endsWith('/question-candidates/candidate-1/figures/artifact-1'))).toBe(true)
    expect(screen.queryByText('这张配图还没有可核对的图像。')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
  })

  it('补图资产加载失败时不能批准', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({
        content_hash: contentHash,
        version: contentHash === NEXT ? 2 : 1,
        figures: contentHash === NEXT
          ? [{ artifact_id: 'artifact-1', path: '/api/v1/question-candidates/candidate-1/figures/artifact-1' }]
          : [],
      }))),
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, () => (
        HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: 'missing' } }, { status: 404 })
      )),
    )
    render(<ReviewWorkbench />)

    await submitSupplement(user)
    expect(await screen.findByText(/撤销了原来的批准信息/)).toBeVisible()
    expect((await screen.findAllByText('配图 artifact-1 的图像没有加载，不能据此通过。')).length).toBeGreaterThan(0)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled())
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
  })

  it('图片解码失败时批量通过也必须被拦下', async () => {
    const user = userEvent.setup()
    installFailedImageDecode()
    try {
      render(<ReviewWorkbench />)

      expect((await screen.findAllByText('有片段图像没有解码成功，不能据此通过。')).length).toBeGreaterThan(0)
      expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()

      await user.click(screen.getByRole('button', { name: '选择题目 · 批量处理' }))
      await user.click(await screen.findByRole('checkbox', { name: /2026年徐汇期末/ }))
      await user.click(screen.getByRole('button', { name: '批量通过' }))

      expect(await screen.findByText(/确认材料没有就绪/)).toBeVisible()
      expect(screen.getByText(/有片段图像没有解码成功/)).toBeVisible()
      expect(screen.getByRole('button', { name: '确认通过' })).toBeDisabled()
      expect(calls.some((call) => call.url.endsWith('/reviews/batch'))).toBe(false)
    } finally {
      restoreImageDecode()
    }
  })

  it('新版候选发现裁漏内容时可以退回裁剪：先读修订号再退回，成功后提示并给出裁剪审核入口', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/imports/${JOB}/regions`, () => HttpResponse.json({ job_id: JOB, revision: 7, status: 'awaiting_region_review' })),
      http.post(`${BASE}/imports/${JOB}/regions/reopen`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json({ job_id: JOB, revision: 8, status: 'awaiting_region_review' })
      }),
    )
    render(<ReviewWorkbench />)

    await user.click(await screen.findByRole('button', { name: '退回裁剪修改' }))

    // 二次确认必须写清后果，未确认前不能退回。
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('当前确认材料会失效')
    expect(dialog).toHaveTextContent('已识别的候选需要重新生成')
    expect(calls.some((call) => call.url.endsWith('/regions/reopen'))).toBe(false)

    await user.click(screen.getByRole('button', { name: '确认退回裁剪' }))

    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/regions/reopen'))).toBe(true))
    // 修订号只能来自服务端当前值，不能本地猜一个。
    expect(calls.find((call) => call.url.endsWith('/regions/reopen'))?.body).toEqual({ expected_revision: 7 })
    expect(await screen.findByRole('status')).toHaveTextContent('已退回裁剪审核，需重新确认材料并重新识别')
    expect(screen.getByRole('link', { name: '去第一次裁剪审核' })).toHaveAttribute('href', `/imports/crop-review?job=${JOB}`)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('服务端拒绝退回裁剪时显示服务端原因并引导显式重新处理', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/imports/${JOB}/regions`, () => HttpResponse.json({ job_id: JOB, revision: 3 })),
      http.post(`${BASE}/imports/${JOB}/regions/reopen`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json({
          error: { code: 'VALIDATION_ERROR', message: '已正式发布或已建立正式关联的候选不能重开裁剪，请显式重新处理' },
        }, { status: 400 })
      }),
    )
    render(<ReviewWorkbench />)

    await user.click(await screen.findByRole('button', { name: '退回裁剪修改' }))
    await user.click(await screen.findByRole('button', { name: '确认退回裁剪' }))

    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/regions/reopen'))).toBe(true))
    expect(calls.find((call) => call.url.endsWith('/regions/reopen'))?.body).toEqual({ expected_revision: 3 })
    expect(await screen.findByText(/已正式发布或已建立正式关联的候选不能重开裁剪，请显式重新处理/)).toBeVisible()
    expect(screen.getByText(/这里不会自动重跑 MinerU 或自动重新识别，请在导入中心对这道题所属的任务显式重新处理/)).toBeVisible()
    expect(screen.queryByText(/已退回裁剪审核/)).not.toBeInTheDocument()
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
  })

  it('历史候选没有确认材料，不显示退回裁剪修改', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ bundle_hash: null, content_hash: null }))),
    )
    render(<ReviewWorkbench />)

    expect(await screen.findByLabelText('来源对照')).toBeVisible()
    expect(screen.queryByRole('button', { name: '退回裁剪修改' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('退回裁剪')).not.toBeInTheDocument()
    expect(calls.some((call) => call.url.endsWith('/regions/reopen'))).toBe(false)
    await user.click(screen.getByRole('button', { name: '选择题目 · 批量处理' }))
    expect(screen.queryByRole('button', { name: '退回裁剪修改' })).not.toBeInTheDocument()
  })

  it('受控预览路径用反斜杠伪造任务段时不显示退回入口，也不发任何退回请求', async () => {
    const imports: string[] = []
    const parts: SourceComparisonPartDto[] = [previewPart('stem-1', 2, `/api/v1/imports/${JOB}\\..\\${OTHER_JOB}/pages/2/preview`)]
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json({ ...comparison(), parts })),
      http.get(`${BASE}/imports/:jobId/regions`, ({ request }) => {
        imports.push(`GET ${request.url}`)
        return HttpResponse.json({ job_id: JOB, revision: 7, status: 'awaiting_region_review' })
      }),
      http.post(`${BASE}/imports/:jobId/regions/reopen`, ({ request }) => {
        imports.push(`POST ${request.url}`)
        return HttpResponse.json({ job_id: JOB, revision: 8, status: 'awaiting_region_review' })
      }),
    )
    render(<ReviewWorkbench />)

    await screen.findByRole('img', { name: '片段 stem-1' })
    expect(screen.queryByRole('button', { name: '退回裁剪修改' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('退回裁剪')).not.toBeInTheDocument()
    expect(imports).toEqual([])
    // 根因：`\` 会被 axios / 浏览器当成 '/' 并把 '..' 折叠掉，这段路径不能被当成本任务。
    expect(sourceJobId({ parts })).toBeNull()
  })

  it('一段路径是空串、另一段指向另一个任务时，退回入口不出现，也不发 reopen 请求', async () => {
    const imports: string[] = []
    const parts: SourceComparisonPartDto[] = [
      previewPart('stem-1', 2, ''),
      previewPart('ans-1', 6, `/api/v1/imports/${OTHER_JOB}/pages/6/preview`),
    ]
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json({ ...comparison(), parts })),
      http.get(`${BASE}/imports/:jobId/regions`, ({ request }) => {
        imports.push(`GET ${request.url}`)
        return HttpResponse.json({ job_id: OTHER_JOB, revision: 5, status: 'awaiting_region_review' })
      }),
      http.post(`${BASE}/imports/:jobId/regions/reopen`, ({ request }) => {
        imports.push(`POST ${request.url}`)
        return HttpResponse.json({ job_id: OTHER_JOB, revision: 6, status: 'awaiting_region_review' })
      }),
    )
    render(<ReviewWorkbench />)

    await screen.findByRole('img', { name: '片段 stem-1' })
    expect(screen.queryByRole('button', { name: '退回裁剪修改' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('退回裁剪')).not.toBeInTheDocument()
    expect(imports).toEqual([])
    // 根因：空串是带了 page_preview_path 却核对不出任务，不能跳过；跳过后就会拿另一个任务去退回。
    expect(sourceJobId({ parts })).toBeNull()
  })

  it('多段路径都指向同一个任务时仍能退回裁剪：先读修订号再退回，成功后提示', async () => {
    const user = userEvent.setup()
    const flow: string[] = []
    const parts: SourceComparisonPartDto[] = [
      previewPart('stem-1', 2, `/api/v1/imports/${JOB}/pages/2/preview`),
      previewPart('ans-1', 6, `/api/v1/imports/${JOB}/pages/6/preview`),
    ]
    expect(sourceJobId({ parts })).toBe(JOB)
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json({ ...comparison(), parts })),
      http.get(`${BASE}/imports/${JOB}/regions`, ({ request }) => {
        flow.push(`GET ${request.url}`)
        return HttpResponse.json({ job_id: JOB, revision: 11, status: 'awaiting_region_review' })
      }),
      http.post(`${BASE}/imports/${JOB}/regions/reopen`, async ({ request }) => {
        flow.push(`POST ${request.url}`)
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json({ job_id: JOB, revision: 12, status: 'awaiting_region_review' })
      }),
    )
    render(<ReviewWorkbench />)

    const reopen = await screen.findByRole('button', { name: '退回裁剪修改' })
    await waitFor(() => expect(reopen).toBeEnabled())
    await user.click(reopen)
    expect(await screen.findByRole('dialog')).toHaveTextContent('当前确认材料会失效')
    await user.click(screen.getByRole('button', { name: '确认退回裁剪' }))

    await waitFor(() => expect(flow).toHaveLength(2))
    expect(flow[0]).toBe(`GET ${BASE}/imports/${JOB}/regions`)
    expect(flow[1]).toBe(`POST ${BASE}/imports/${JOB}/regions/reopen`)
    expect(calls.find((call) => call.url.endsWith('/regions/reopen'))?.body).toEqual({ expected_revision: 11 })
    expect(await screen.findByRole('status')).toHaveTextContent('已退回裁剪审核，需重新确认材料并重新识别')
  })
})
