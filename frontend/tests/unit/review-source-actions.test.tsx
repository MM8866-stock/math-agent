// 模块职责：前端自动化测试（frontend/tests/unit/review-source-actions.test.tsx）。

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SourceComparisonPartDto } from '@/lib/api'
import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import { clearSourceMaterialCache } from '@/features/reviews/sourceMaterialCache'
import { reviewTokens, sourceJobId } from '@/features/reviews/sourceReview'
import { installFailedImageDecode, restoreImageDecode } from '../helpers/image-decode'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BUNDLE = 'a'.repeat(64)
const CONTENT = 'b'.repeat(64)
const NEXT = 'c'.repeat(64)
const CONFIG = 'd'.repeat(64)
const visualPreview = (hash = CONFIG) => ({ available: true, reason: null, configuration_hash: hash, purpose: 'question_secondary_review', model_name: 'vision-model', process_policy_version: 3, parameters: { max_input_chars: 24000, max_output_tokens: 32768, timeout_seconds: 120, max_attempts: 1 } })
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
    job_id: JOB,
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

describe('第二次审核动作', () => {
  let contentHash = CONTENT
  const calls: Array<{ method: string; url: string; body: unknown }> = []

  beforeEach(() => {
    contentHash = CONTENT
    calls.length = 0
    // 材料缓存是模块级单例：用例之间必须从冷缓存开始，否则前一条缓存的同 sha 材料
    // 会让本条用 server.use() 覆盖的失败响应根本不被请求（用例内部的暖缓存复用语义不受影响）。
    clearSourceMaterialCache()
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
      http.get(`${BASE}/question-candidates/:id/reparse-preview`, () => HttpResponse.json(visualPreview())),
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

  it('组卷网解析图可框选、重排并改框，保存后按新版本单独批准', async () => {
    const sourceType = 'zjw_question'
    const answerSha = '7'.repeat(64)
    const endpoint = `${BASE}/question-candidates/candidate-1`
    const figure = (id: string) => ({ artifact_id: id, path: `/api/v1/question-candidates/candidate-1/figures/${id}`, role: 'solution' })
    let current = candidate({ source_type: sourceType })
    const callsForFigures: Array<{ version: number; rects: number[][] }> = []
    server.use(
      http.get(`${endpoint}/review-context`, () => HttpResponse.json({ ...reviewContext(), candidate: current })),
      http.get(`${endpoint}/source-comparison`, () => HttpResponse.json({
        ...comparison(),
        source_type: sourceType,
        version: current.version,
        content_hash: current.content_hash,
        crop_pdf_path: null,
        crop_pdf_sha256: null,
        parts: [
          { part_id: 'stem', role: 'question', image_sha256: '1'.repeat(64), image_path: '/api/v1/question-candidates/candidate-1/source-materials/parts/stem' },
          { part_id: 'answer', role: 'answer_solution', image_sha256: answerSha, image_path: '/api/v1/question-candidates/candidate-1/source-materials/parts/answer' },
        ],
      })),
      http.get(`${endpoint}/figures/:id`, () => new HttpResponse(new Blob(['crop'], { type: 'image/png' }))),
      http.put(`${endpoint}/solution-figures`, async ({ request }) => {
        const body = await request.json() as { version: number; rects: number[][] }
        expect(body).toMatchObject({
          version: current.version, bundle_hash: BUNDLE, content_hash: current.content_hash,
          source_part_id: 'answer', image_sha256: answerSha, reason: '对照原图',
        })
        callsForFigures.push(body)
        const version = body.version + 1
        const figures = body.rects.map((_, index) => figure(`crop-${version}-${index}`))
        current = candidate({
          source_type: sourceType, version, figures,
          content_hash: version === 2 ? NEXT : CONFIG,
          split_evidence: {
            problems: [],
            figure_refs: figures.map((item, index) => ({
              ...item, kind: 'zjw_solution_crop', source_part_id: 'answer', rect: body.rects[index],
            })),
          },
        })
        return HttpResponse.json(current)
      }),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    const answer = await screen.findByRole('button', { name: '答案解析合并原图' })
    expect(screen.queryByRole('button', { name: '框选解析配图' })).not.toBeInTheDocument()
    await waitFor(() => expect(answer).toBeEnabled())
    await user.click(answer)
    await user.click(screen.getByRole('button', { name: '框选解析配图' }))
    let dialog = within(await screen.findByRole('dialog', { name: '框选解析配图' }))

    const surface = dialog.getByRole('img', { name: '用于框选配图的解析原图' }).parentElement
    if (!surface) throw new Error('解析原图缺少框选区域')
    vi.spyOn(surface, 'getBoundingClientRect').mockReturnValue(new DOMRect(30, 40, 400, 500))
    surface.setPointerCapture = vi.fn()
    fireEvent.pointerDown(surface, { isPrimary: true, button: 0, clientX: 70, clientY: 90, pointerId: 1 })
    fireEvent.pointerMove(surface, { isPrimary: true, clientX: 190, clientY: 140, pointerId: 1 })
    fireEvent.pointerUp(surface, { isPrimary: true, clientX: 190, clientY: 140, pointerId: 1 })
    expect(dialog.getByRole('button', { name: '编辑第 1 幅' })).toBeVisible()

    for (const [field, value] of [['左', '100'], ['上', '300'], ['右', '400'], ['下', '450']]) {
      await user.type(dialog.getByRole('spinbutton', { name: `图框${field}` }), value)
    }
    await user.click(dialog.getByRole('button', { name: '应用图框' }))
    await user.click(dialog.getByRole('button', { name: '上移第 2 幅' }))
    await user.type(dialog.getByRole('textbox', { name: '补图理由' }), '对照原图')
    await user.click(dialog.getByRole('button', { name: '保存解析配图' }))
    expect(await screen.findByText(/已保存 2 幅解析配图/)).toBeVisible()
    expect(callsForFigures[0]?.rects).toEqual([[100, 300, 400, 450], [100, 100, 400, 200]])
    expect(calls.filter((call) => call.url.endsWith('/approve'))).toEqual([])
    await waitFor(() => expect(screen.getByRole('button', { name: '框选解析配图' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '框选解析配图' }))
    dialog = within(await screen.findByRole('dialog', { name: '框选解析配图' }))
    await user.click(dialog.getByRole('button', { name: '编辑第 1 幅' }))
    const edge = dialog.getByRole('spinbutton', { name: '图框上' })
    expect(edge).toHaveValue(300)
    await user.clear(edge)
    await user.type(edge, '280')
    await user.click(dialog.getByRole('button', { name: '应用图框' }))
    await user.type(dialog.getByRole('textbox', { name: '补图理由' }), '对照原图')
    await user.click(dialog.getByRole('button', { name: '保存解析配图' }))
    await waitFor(() => expect(callsForFigures).toHaveLength(2))
    expect(callsForFigures[1]).toMatchObject({ version: 2, rects: [[100, 280, 400, 450], [100, 100, 400, 200]] })
    const approve = await screen.findByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    expect(calls.filter((call) => call.url.endsWith('/approve'))).toEqual([])
    await user.click(approve)
    await waitFor(() => expect(calls.find((call) => call.url.endsWith('/approve'))?.body).toMatchObject({
      version: 3, bundle_hash: BUNDLE, content_hash: CONFIG,
    }))
  })

  it.each([
    { changedSource: false, mismatchedRevision: false, label: '核对经确认的新版本后重新保存' },
    { changedSource: true, mismatchedRevision: false, label: '原解析图变化时保留草稿并禁止保存' },
    { changedSource: false, mismatchedRevision: true, label: '两份最新快照版本不一致时禁止重提' },
    { changedSource: false, mismatchedRevision: false, invalidAsset: true, label: '同版本素材失效时保留具体原因并禁止重提' },
  ])('解析配图保存冲突时，$label', async ({ changedSource, mismatchedRevision, invalidAsset }) => {
    const endpoint = `${BASE}/question-candidates/candidate-1`
    const answerSha = '7'.repeat(64)
    const otherSha = '8'.repeat(64)
    const oldRect = [50, 100, 240, 200]
    const editedRect = [50, 125, 240, 200]
    const latestRect = [55, 130, 245, 205]
    const addedRect = [55, 315, 245, 390]
    const crop = { artifact_id: 'old-crop', path: '/api/v1/question-candidates/candidate-1/figures/old-crop', role: 'solution' }
    const added = { artifact_id: 'new-crop', path: '/api/v1/question-candidates/candidate-1/figures/new-crop', role: 'solution' }
    const writes: unknown[] = []
    const refreshReads = new Set<string>()
    const assetMessage = '题干公式的原始图片无法核验，请重新加载'
    let version = 1
    const hashFor = () => version === 1 ? CONTENT : version === 2 ? NEXT : CONFIG
    const current = () => candidate({
      source_type: 'zjw_question', version, content_hash: hashFor(), figures: version === 2 ? [crop, added] : [crop],
      split_evidence: {
        problems: [],
        figure_refs: [{
          ...crop, kind: 'zjw_solution_crop', source_part_id: 'answer',
          rect: version === 1 ? oldRect : version === 2 ? latestRect : editedRect,
        }, ...(version === 2 ? [{ ...added, kind: 'zjw_solution_crop', source_part_id: 'answer', rect: addedRect }] : [])],
      },
    })
    server.use(
      http.get(`${endpoint}/review-context`, () => {
        if (writes.length === 1) refreshReads.add('review-context')
        return HttpResponse.json({ ...reviewContext(), candidate: current() })
      }),
      http.get(`${endpoint}/source-comparison`, () => {
        if (writes.length === 1) refreshReads.add('source-comparison')
        return HttpResponse.json({
          ...comparison(), source_type: 'zjw_question', version: version === 2 && mismatchedRevision ? 1 : version,
          content_hash: hashFor(),
          crop_pdf_path: null, crop_pdf_sha256: null,
          parts: [
            { part_id: 'stem', role: 'question', image_sha256: '1'.repeat(64), image_path: '/api/v1/question-candidates/candidate-1/source-materials/parts/stem' },
            { part_id: 'answer', role: 'answer_solution', image_sha256: version > 1 && changedSource ? otherSha : answerSha,
              image_path: '/api/v1/question-candidates/candidate-1/source-materials/parts/answer' },
          ],
        })
      }),
      http.get(`${endpoint}/figures/:id`, () => new HttpResponse(new Blob(['crop'], { type: 'image/png' }))),
      http.put(`${endpoint}/solution-figures`, async ({ request }) => {
        writes.push(await request.json())
        if (version === 1) {
          if (!invalidAsset) version = 2
          return HttpResponse.json({
            error: { code: 'VERSION_CONFLICT', message: invalidAsset ? assetMessage : 'Question candidate version conflict' },
          }, { status: 409 })
        }
        version = 3
        return HttpResponse.json(current())
      }),
    )
    render(<ReviewWorkbench />)
    const user = userEvent.setup()
    const answer = await screen.findByRole('button', { name: '答案解析合并原图' })
    await waitFor(() => expect(answer).toBeEnabled())
    await user.click(answer)
    await user.click(screen.getByRole('button', { name: '框选解析配图' }))
    const modal = await screen.findByRole('dialog', { name: '框选解析配图' })
    const dialog = within(modal)
    await user.click(dialog.getByRole('button', { name: '编辑第 1 幅' }))
    const top = dialog.getByRole('spinbutton', { name: '图框上' })
    expect(top).toHaveValue(100)
    await user.clear(top)
    await user.type(top, '125')
    await user.click(dialog.getByRole('button', { name: '应用图框' }))
    const reason = dialog.getByRole('textbox', { name: '补图理由' })
    await user.type(reason, '沿标注上缘改框')
    const save = dialog.getByRole('button', { name: '保存解析配图' })
    await user.click(save)

    const reload = await dialog.findByRole('button', { name: '加载最新版本' })
    expect(modal).toBeVisible()
    expect(reason).toHaveValue('沿标注上缘改框')
    expect(dialog.getByRole('button', { name: '编辑第 1 幅' })).toBeVisible()
    expect(save).toBeDisabled()
    expect(writes).toEqual([expect.objectContaining({
      version: 1, bundle_hash: BUNDLE, content_hash: CONTENT, source_part_id: 'answer', image_sha256: answerSha,
      rects: [editedRect], reason: '沿标注上缘改框',
    })])
    if (invalidAsset) expect(dialog.getByText(assetMessage, { exact: false })).toBeVisible()
    await user.click(reload)
    await waitFor(() => expect(refreshReads).toEqual(new Set(['review-context', 'source-comparison'])))
    if (changedSource || mismatchedRevision || invalidAsset) {
      const notice = changedSource
        ? /解析原图或来源材料已变化/
        : mismatchedRevision ? /未取得一致的最新版本/ : /候选题版本未更新/
      expect(await dialog.findByText(notice)).toBeVisible()
      expect(reason).toHaveValue('沿标注上缘改框')
      expect(dialog.getByRole('button', { name: '编辑第 1 幅' })).toBeVisible()
      expect(dialog.queryByRole('checkbox', { name: /已核对最新版本/ })).not.toBeInTheDocument()
      expect(save).toBeDisabled()
      expect(writes).toHaveLength(1)
      return
    }

    const useDraft = await dialog.findByRole('checkbox', { name: /已核对最新版本.*替换已保存的解析配图/ })
    expect(dialog.getByText(/最新版本 v2.*2 幅/)).toBeVisible()
    expect(useDraft).not.toBeChecked()
    expect(save).toBeDisabled()
    expect(reason).toHaveValue('沿标注上缘改框')
    expect(writes).toHaveLength(1)
    await user.click(useDraft)
    expect(save).toBeDisabled()
    await user.click(dialog.getByRole('checkbox', { name: /确认配图从 2 幅调整为 1 幅/ }))
    expect(writes).toHaveLength(1)
    await user.click(save)
    await waitFor(() => expect(modal).not.toBeInTheDocument())
    expect(writes[1]).toMatchObject({
      version: 2, bundle_hash: BUNDLE, content_hash: NEXT, source_part_id: 'answer', image_sha256: answerSha,
      rects: [editedRect], reason: '沿标注上缘改框', confirm_fewer: true,
    })
    expect(calls.filter((call) => call.url.endsWith('/approve'))).toEqual([])
  })

  it('批准后迟到列表不含当前题时，用户在新题上的编辑不能被静默清空', async () => {
    const user = userEvent.setup()
    let approved = false
    let release!: () => void
    const gate = new Promise<void>((resolve) => { release = resolve })
    const item = (id: string) => ({ ...candidate({ id }), paper_id: 'paper-1', paper_title: '2026年徐汇期末',
      review_route: 'required', question_id: null, quality_status: null })
    server.use(
      // 批准后这条延迟响应只含 candidate-3：B 已被别的会话处理或翻页移走。
      http.get(`${BASE}/reviews`, async () => {
        if (approved) await gate
        return HttpResponse.json({ items: approved ? [item('candidate-3')] : [item('candidate-1'), item('candidate-2')],
          total: approved ? 1 : 2, page: 1, page_size: 20 })
      }),
      http.get(`${BASE}/question-candidates/:id/review-context`, ({ params }) => {
        const id = String(params.id)
        return HttpResponse.json(reviewContext({ id, question_no: id === 'candidate-2' ? '13' : id === 'candidate-3' ? '14' : '12',
          stem_text: id === 'candidate-2' ? '下一题无需等待列表' : id === 'candidate-3' ? '第三方会话移入' : '已知集合 A…' }))
      }),
      http.get(`${BASE}/question-candidates/:id/source-comparison`, ({ params }) => (
        HttpResponse.json({ ...comparison(), candidate_id: String(params.id) })
      )),
      http.post(`${BASE}/question-candidates/:id/approve`, () => {
        approved = true
        return HttpResponse.json({ candidate_id: 'candidate-1', status: 'approved', formal_question: null })
      }),
    )
    render(<ReviewWorkbench initialPaperId="paper-1" onExit={vi.fn()} />)
    try {
      const approve = await screen.findByRole('button', { name: '通过并保存' })
      await waitFor(() => expect(approve).toBeEnabled())
      await user.click(approve)
      // 上下文先到：B 已经打开，用户开始改。
      expect(await screen.findByText('原卷题号 13')).toBeVisible()
      await user.click(screen.getByRole('button', { name: '编辑题目' }))
      await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
      await user.type(screen.getByLabelText('题干'), '用户正在改的草稿')
      expect(screen.getByLabelText('题干')).toHaveValue('下一题无需等待列表用户正在改的草稿')
    } finally {
      release()
    }
    // 迟到列表不含 B：既不能切到 candidate-3，也不能把 B 的未保存草稿清空。
    // 队列已变但用户有未保存编辑时，只提示并保留当前题目，不静默换题。
    expect(await screen.findByText(
      '待审队列已变化，当前题目已不在最新队列中；已保留当前题目及编辑内容，请核对后手动返回队列。',
    )).toBeVisible()
    expect(screen.getByLabelText('题干')).toHaveValue('下一题无需等待列表用户正在改的草稿')
    expect(screen.queryByText('第三方会话移入')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '保存并继续' })).not.toBeInTheDocument()
  })

  it('通过后下一题不等待列表刷新，迟到列表不重复加载上下文', async () => {
    const user = userEvent.setup()
    let approved = false
    let release!: () => void
    const gate = new Promise<void>((resolve) => { release = resolve })
    const contexts: string[] = []
    const item = (id: string) => ({ ...candidate({ id }), paper_id: 'paper-1', paper_title: '2026年徐汇期末',
      review_route: 'required', question_id: null, quality_status: null })
    server.use(
      http.get(`${BASE}/reviews`, async () => {
        if (approved) await gate
        return HttpResponse.json({ items: approved ? [item('candidate-2')] : [item('candidate-1'), item('candidate-2')],
          total: approved ? 1 : 2, page: 1, page_size: 20 })
      }),
      http.get(`${BASE}/question-candidates/:id/review-context`, ({ params }) => {
        const id = String(params.id)
        contexts.push(id)
        return HttpResponse.json(reviewContext({ id, question_no: id === 'candidate-2' ? '13' : '12',
          stem_text: id === 'candidate-2' ? '下一题无需等待列表' : '已知集合 A…' }))
      }),
      http.get(`${BASE}/question-candidates/:id/source-comparison`, ({ params }) => (
        HttpResponse.json({ ...comparison(), candidate_id: String(params.id) })
      )),
      http.post(`${BASE}/question-candidates/:id/approve`, () => {
        approved = true
        return HttpResponse.json({ candidate_id: 'candidate-1', status: 'approved', formal_question: null })
      }),
    )
    render(<ReviewWorkbench initialPaperId="paper-1" onExit={vi.fn()} />)
    try {
      const approve = await screen.findByRole('button', { name: '通过并保存' })
      await waitFor(() => expect(approve).toBeEnabled())
      await user.click(approve)
      expect(await screen.findByText('原卷题号 13')).toBeVisible()
      expect(contexts.filter((id) => id === 'candidate-2')).toHaveLength(1)
    } finally {
      release()
    }
    await waitFor(() => expect(screen.getByText('本页第 1 / 1 题')).toBeVisible())
    expect(contexts.filter((id) => id === 'candidate-2')).toHaveLength(1)
  })

  it('区分摘要齐全、缺失和历史题目', () => {
    expect(reviewTokens({ bundle_hash: BUNDLE, content_hash: CONTENT })).toEqual({ kind: 'confirmed', bundleHash: BUNDLE, contentHash: CONTENT })
    expect(reviewTokens({})).toEqual({ kind: 'legacy' })
    expect(reviewTokens({ bundle_hash: BUNDLE, content_hash: null })).toEqual({ kind: 'incomplete' })
  })

  it('新版批准提交当前展示的版本和两份摘要，不显示冗余说明', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    expect(await screen.findByText('答案：原卷没有')).toBeVisible()
    expect(screen.getByText('解析：未纳入')).toBeVisible()
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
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
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
    // 默认只读：这个字段此刻只有渲染结果，没有输入框；点按钮才进入源码编辑态。
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
    const stem = screen.getByLabelText('题干')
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

  it.each(['paper', 'zjw_question'])('保存 %s 题目时保留原题材料和查看状态，不重复下载', async (sourceType) => {
    const materialRequests: string[] = []
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => {
        const data = comparison(contentHash)
        const parts = [data.parts[0], { ...previewPart('answer-1', 3, `/api/v1/imports/${JOB}/pages/3/preview`), role: 'answer' }]
        return HttpResponse.json({
          ...data,
          ...(sourceType === 'zjw_question' ? { source_type: sourceType, crop_pdf_path: null, crop_pdf_sha256: null, region_revision: null, bound_region_revision: null } : {}),
          parts: sourceType === 'zjw_question' ? parts.map((part) => ({ ...part, page_no: null, rect: null, page_preview_path: undefined })) : parts,
          field_refs: { stem_markdown: ['stem-1'], answer: ['answer-1'], solution: [] },
        })
      }),
      http.get(`${BASE}/question-candidates/:id/source-materials/*`, ({ request }) => {
        materialRequests.push(request.url)
        return new HttpResponse(new Blob(['material']))
      }),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, ({ request }) => {
        materialRequests.push(request.url)
        return new HttpResponse(new Blob(['page']))
      }),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: /^答案/ }))
    const part = screen.getByRole('img', { name: '原题 · 答案' })
    const partUrl = part.getAttribute('src')
    // 组卷网来源没有逐题材料 PDF：对照栏不该留空的详情栏。
    const details = sourceType === 'paper' ? screen.getByText('逐题材料 PDF').closest('details') : null
    // 基线：展开 PDF 之前就记一次，展开本身也不该再下载。
    const requestsBeforeSave = [...materialRequests]
    if (sourceType === 'zjw_question') {
      // 组卷网来源没有逐题材料 PDF：对照栏里不留空的详情栏（原来源对照区另有自己的 details，不算）。
      expect(screen.queryByText('逐题材料 PDF')).not.toBeInTheDocument()
      expect(screen.getByLabelText('确认材料对照').querySelector('details')).toBeNull()
    } else {
      // 展开逐题材料 PDF：保存后必须保持展开并复用同一个对象 URL。
      expect(details).not.toHaveAttribute('open')
      await user.click(screen.getByText('逐题材料 PDF'))
      expect(details).toHaveAttribute('open')
    }
    const pdf = details ? await screen.findByTitle('逐题材料 PDF') : null
    const pdfUrl = pdf?.getAttribute('src')

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
    await user.type(screen.getByLabelText('题干'), '已改')
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())

    expect(materialRequests).toEqual(requestsBeforeSave)
    expect(screen.getByRole('img', { name: '原题 · 答案' })).toBe(part)
    expect(part).toHaveAttribute('src', partUrl)
    if (details) {
      expect(screen.getByText('逐题材料 PDF').closest('details')).toBe(details)
      expect(details).toHaveAttribute('open')
      expect(screen.getByTitle('逐题材料 PDF')).toBe(pdf)
      expect(pdf).toHaveAttribute('src', pdfUrl)
    }
    expect(URL.revokeObjectURL).not.toHaveBeenCalled()
  })

  it('保存正文不清除未恢复的图片错误', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    const part = await screen.findByRole('img', { name: '原题 · 题面' })
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())

    fireEvent.error(part)
    expect((await screen.findAllByText('有片段图像没有解码成功，不能据此通过。')).length).toBeGreaterThan(0)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled())

    // 保存正文后材料没变：未恢复的图片错误必须保留，不能借保存把它清掉。
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
    await user.type(screen.getByLabelText('题干'), '已改')
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))

    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
    expect(screen.getAllByText('有片段图像没有解码成功，不能据此通过。').length).toBeGreaterThan(0)
    expect(URL.revokeObjectURL).not.toHaveBeenCalled()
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
    expect(screen.getAllByLabelText('题干')[1]).toHaveTextContent('已知集合 A…')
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

  it('已确认区域不再显示补图入口，确认材料照常可用', async () => {
    render(<ReviewWorkbench />)

    // 先等这一块渲染出来：片段图像在，说明正是原来放补图入口的那块区域，接着才能断言入口不在。
    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '提交补图' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('补图左边界')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('补图理由')).not.toBeInTheDocument()
    expect(screen.queryByRole('img', { name: '补图选框 stem-1' })).not.toBeInTheDocument()
    expect(screen.queryByText('在已确认片段内补图')).not.toBeInTheDocument()
    // 材料对照本身照常工作：没有补图入口也不影响可批准状态。
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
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
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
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

    const user = userEvent.setup()
    const editor = await screen.findByRole('region', { name: '候选题编辑' })
    // 默认只读：题干显示候选存储的正文，页面上没有这个字段的输入框。
    expect(within(editor).getByLabelText('题干')).toHaveTextContent('候选题干')
    expect(within(editor).queryAllByRole('textbox')).toHaveLength(0)
    // 进入源码编辑态后才看得到四行选项的原始值（含 $）。
    await user.click(within(editor).getByRole('button', { name: '编辑题目' }))
    for (const label of ['选项 A', '选项 B', '选项 C', '选项 D']) {
      await user.click(within(editor).getByRole('button', { name: `编辑${label}源码` }))
    }
    // 「选项 A」这个字段名仍然指向该字段：只读容器与编辑态 textarea 都被它标住。
    expect(within(editor).getByLabelText('选项 A')).toHaveValue('$0$')
    // 同区域另有「备注」textarea（aria-label="备注"），按选项名精确取四个，不靠数量兜底。
    const optionFields = ['选项 A', '选项 B', '选项 C', '选项 D']
      .map((label) => within(editor).getByLabelText(label))
    expect(optionFields).toHaveLength(4)
    expect(optionFields.map((field) => (field as HTMLTextAreaElement).value)).toEqual([
      '$0$',
      String.raw`$\frac{35}{7}$`,
      '$2$',
      '$3$',
    ])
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

    expect(await screen.findByText('已整理格式，保存后生效。')).toBeVisible()
    expect(screen.getByLabelText('题干')).toHaveTextContent('已按来源原文整理的题干')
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

  it('保存后新材料仍不一致时不自动批准', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
        ...reviewContext(),
        presentation: { markdown: '', stem_text: '已按来源原文整理的题干', options: ['1', '2'], question_type: 'choice' },
      })),
      // 首次对照与候选摘要一致（门禁就绪）；保存后（contentHash 已变）回到的对照仍不一致。
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () =>
        HttpResponse.json(comparison(contentHash === NEXT ? 'd'.repeat(64) : CONTENT))),
    )
    render(<ReviewWorkbench />)

    const approve = await screen.findByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)

    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))
    // 必须先观察到「门禁重新收紧」，否则不能只凭「还没发请求」断定拦截成立。
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled(), { timeout: 5000 })
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
  })

  it('保存后新材料加载失败时不自动批准', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
        ...reviewContext(),
        presentation: { markdown: '', stem_text: '已按来源原文整理的题干', options: ['1', '2'], question_type: 'choice' },
      })),
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => (contentHash === NEXT
        ? HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'boom' } }, { status: 500 })
        : HttpResponse.json(comparison(CONTENT)))),
    )
    render(<ReviewWorkbench />)

    const approve = await screen.findByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)

    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled(), { timeout: 5000 })
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
  })

  it('保存后材料门禁未就绪时切题，不补发批准', async () => {
    const user = userEvent.setup()
    let releaseComparison!: () => void
    const comparisonGate = new Promise<void>((resolve) => { releaseComparison = resolve })
    const item = (id: string, no: string) => ({ id, review_route: 'required', status: 'review_required',
      question_type: 'choice', stem_text: '已知集合 A…', question_no: no, paper_id: 'paper-1',
      paper_title: '2026年徐汇期末', question_id: null, quality_status: null, version: 1 })
    server.use(
      // 队列里放两道题，切题按钮才有去处。
      http.get(`${BASE}/reviews`, () => HttpResponse.json({
        items: [item('candidate-1', '12'), item('candidate-2', '13')], total: 2, page: 1, page_size: 20,
      })),
      http.get(`${BASE}/question-candidates/:id/review-context`, ({ params }) => HttpResponse.json(
        String(params.id) === 'candidate-2'
          ? reviewContext({ id: 'candidate-2', question_no: '13', stem_text: '下一题' })
          : {
            ...reviewContext(),
            presentation: { markdown: '', stem_text: '已按来源原文整理的题干', options: ['1', '2'], question_type: 'choice' },
          },
      )),
      http.get(`${BASE}/question-candidates/:id/source-comparison`, async ({ params }) => {
        // 只有保存后（contentHash 已是 NEXT）才挂起，首次加载必须正常就绪。
        if (contentHash === NEXT && String(params.id) === 'candidate-1') await comparisonGate
        return HttpResponse.json({ ...comparison(contentHash), candidate_id: String(params.id) })
      }),
    )
    render(<ReviewWorkbench />)

    const approve = await screen.findByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)
    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))

    // 新材料还在路上时用户切到下一题：迟到的就绪结果不能替用户补发批准。
    await user.click(await screen.findByRole('button', { name: '下一题' }))
    expect(await screen.findByText('原卷题号 13')).toBeVisible()
    releaseComparison()
    await waitFor(() => expect(screen.getByText('原卷题号 13')).toBeVisible())
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
  })

  it('保存后挂起新材料时点开拒绝候选并填写原因，迟到的合法同签名材料不能自动批准', async () => {
    const user = userEvent.setup()
    let releaseComparison!: () => void
    const comparisonGate = new Promise<void>((resolve) => { releaseComparison = resolve })
    let signalLateComparison!: () => void
    const lateComparisonRequested = new Promise<void>((resolve) => { signalLateComparison = resolve })
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
        ...reviewContext({ content_hash: contentHash, version: contentHash === NEXT ? 2 : 1 }),
        presentation: { markdown: '', stem_text: '已按来源原文整理的题干', options: ['1', '2'], question_type: 'choice' },
      })),
      // 保存后的新材料完全合法：身份/version/摘要自洽，签名与点击前一致（不是「材料变了」而是「用户开始别的操作」）。
      // 只在保存后挂起，保证首次门禁正常就绪，挂起的是这次自动批准正在等的新比较。
      http.get(`${BASE}/question-candidates/:id/source-comparison`, async () => {
        if (contentHash === NEXT) {
          signalLateComparison()
          await comparisonGate
        }
        return HttpResponse.json(comparison(contentHash))
      }),
    )
    render(<ReviewWorkbench />)

    const approve = await screen.findByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)
    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))
    // 自动批准正等在门禁上：此时按钮消失/禁用，提示也在核对中。
    await lateComparisonRequested
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)

    // 用户在等待期间显式发起另一个交互：打开本地的「拒绝候选」并填写理由。
    // fireEvent.click 不产生 pointerdown，所以不能靠伪造的 capture 顺序；这里走真实 click 激活。
    fireEvent.click(screen.getByRole('button', { name: '拒绝候选' }))
    const reason = await screen.findByLabelText('拒绝原因')
    fireEvent.change(reason, { target: { value: '题干与来源不一致，需要重新生成' } })
    expect(reason).toHaveValue('题干与来源不一致，需要重新生成')

    // 释放这份合法且签名未变的新材料：门禁会重新完整 ready。
    releaseComparison()
    // 门禁必须真的重新就绪（按钮回到可点），否则「没有 approve」可能只是还没加载完。
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled(), { timeout: 5000 })
    // 但用户已经开始拒绝流程，迟到的就绪结果不能替他自动提交批准。
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
    // 用户显式点击确认拒绝时，提交的只有拒绝，不会有批准。
    fireEvent.click(screen.getByRole('button', { name: '确认拒绝' }))
    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/reject'))).toBe(true))
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
  })

  it('保存后的新材料合法就绪但签名已变时，仍需用户重新确认才批准', async () => {
    const user = userEvent.setup()
    let releasePage!: () => void
    const pageGate = new Promise<void>((resolve) => { releasePage = resolve })
    let signalPageRequest!: () => void
    const pageRequested = new Promise<void>((resolve) => { signalPageRequest = resolve })
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
        ...reviewContext({ content_hash: contentHash, version: contentHash === NEXT ? 2 : 1 }),
        presentation: { markdown: '', stem_text: '已按来源原文整理的题干', options: ['1', '2'], question_type: 'choice' },
      })),
      // 保存后重新裁剪：候选身份、version、contentHash 全部自洽，材料也都取得到。
      // 只把首张片段的原页从第 2 页挪到第 3 页（同一次裁剪任务），片段 id/sha/path、逐题 PDF sha 与响应字节都不变：
      // 片段身份没变，正确的暖缓存应当复用、不该重下；原页是真新增的请求。
      // materialSignature 含 page_no 与 page_preview_path，签名因此真实变化。
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => {
        const base = comparison(contentHash)
        if (contentHash !== NEXT) return HttpResponse.json(base)
        return HttpResponse.json({
          ...base,
          parts: [{
            ...base.parts[0],
            page_no: 3,
            page_preview_path: `/api/v1/imports/${JOB}/pages/3/preview`,
          }],
        })
      }),
      // 新原页给正常 200：新材料本身合法可读，红-绿差异只来自签名变化，不来自资源缺失。
      http.get(`${BASE}/imports/${JOB}/pages/3/preview`, async () => {
        signalPageRequest()
        await pageGate
        return new HttpResponse(new Uint8Array(64).fill(66), { headers: { 'Content-Type': 'image/png' } })
      }),
    )
    render(<ReviewWorkbench />)

    const approve = await screen.findByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    const partCallsBefore = calls.filter((call) => call.url.includes('/source-materials/parts/')).length
    await user.click(approve)

    // 保存后门禁必须重新收紧：新材料确实在重新取，而不是沿用旧就绪状态。
    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))
    await pageRequested
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
    // 片段身份没变，正确的暖缓存不该被这次签名变化牵着重下。
    expect(calls.filter((call) => call.url.includes('/source-materials/parts/')).length).toBe(partCallsBefore)

    releasePage()
    // 新材料全部取回、门禁重新合法就绪——但签名与点击前不同，不能替用户自动提交。
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled(), { timeout: 5000 })
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)

    // 用户重新确认后仍可正常批准，提交的是保存后的版本与新摘要。
    await user.click(screen.getByRole('button', { name: '通过并保存' }))
    await waitFor(() => expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(true))
    const approveCall = calls.find((call) => call.url.endsWith('/approve'))
    expect(approveCall?.body).toMatchObject({ version: 2, content_hash: NEXT })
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
    expect(screen.getByLabelText('题干')).toHaveTextContent('已按来源原文整理的题干')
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
    const part = await screen.findByRole('img', { name: '原题 · 题面' })
    const approve = screen.getByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())

    fireEvent.error(part)

    expect((await screen.findAllByText('有片段图像没有解码成功，不能据此通过。')).length).toBeGreaterThan(0)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled())
    expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)

    await user.click(screen.getByRole('button', { name: '重新加载确认材料' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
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

  it('退回裁剪确认弹窗取消后不发任何请求，入口仍可再次打开', async () => {
    const user = userEvent.setup()
    const reopened: string[] = []
    server.use(
      http.get(`${BASE}/imports/${JOB}/regions`, () => HttpResponse.json({ job_id: JOB, revision: 7, status: 'awaiting_region_review' })),
      http.post(`${BASE}/imports/${JOB}/regions/reopen`, ({ request }) => {
        reopened.push(request.url)
        return HttpResponse.json({ job_id: JOB, revision: 8, status: 'awaiting_region_review' })
      }),
    )
    render(<ReviewWorkbench />)

    const reopen = await screen.findByRole('button', { name: '退回裁剪修改' })
    await user.click(reopen)
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('当前确认材料会失效')

    // ConfirmDialog 的取消按钮文案是「返回」。
    await user.click(within(dialog).getByRole('button', { name: '返回' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    // 取消只关弹窗：不发退回请求，也不弹成功提示。
    expect(reopened).toEqual([])
    expect(screen.queryByText(/已退回裁剪审核/)).not.toBeInTheDocument()

    // 取消不改状态，入口仍能再次打开同一个确认弹窗。
    await user.click(screen.getByRole('button', { name: '退回裁剪修改' }))
    expect(await screen.findByRole('dialog')).toHaveTextContent('当前确认材料会失效')
    expect(reopened).toEqual([])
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

  it('job_id 含反斜杠路径穿越或与原页预览路径冲突时不显示退回入口，也不发任何退回请求', async () => {
    const imports: string[] = []
    const maliciousJobId = `${JOB}\\..\\${OTHER_JOB}`
    const conflictParts: SourceComparisonPartDto[] = [
      previewPart('stem-1', 2, `/api/v1/imports/${OTHER_JOB}/pages/2/preview`),
    ]
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json({ ...comparison(), job_id: maliciousJobId })),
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

    await screen.findByRole('img', { name: '原题 · 题面' })
    expect(screen.queryByRole('button', { name: '退回裁剪修改' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('退回裁剪')).not.toBeInTheDocument()
    expect(imports).toEqual([])
    // 根因：`\` 会被 axios / 浏览器当成 '/' 并把 '..' 折叠掉，非规范 UUID 或与原页路径冲突均必须拒绝。
    expect(sourceJobId({ job_id: maliciousJobId, parts: [] })).toBeNull()
    expect(sourceJobId({ job_id: JOB, parts: conflictParts })).toBeNull()
    expect(sourceJobId({
      job_id: JOB,
      parts: [
        previewPart('stem-1', 2, `/api/v1/imports/${JOB}/pages/2/preview`),
        previewPart('ans-1', 6, `/api/v1/imports/${OTHER_JOB}/pages/6/preview`),
      ],
    })).toBeNull()
    expect(sourceJobId({
      job_id: JOB,
      parts: [previewPart('stem-1', 2, '')],
    })).toBeNull()
  })

  it('job_id 为空串或缺失时不显示退回入口，也不发 reopen 请求', async () => {
    const imports: string[] = []
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json({ ...comparison(), job_id: '' })),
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

    await screen.findByRole('img', { name: '原题 · 题面' })
    expect(screen.queryByRole('button', { name: '退回裁剪修改' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('退回裁剪')).not.toBeInTheDocument()
    expect(imports).toEqual([])
    expect(sourceJobId({ job_id: '', parts: [] })).toBeNull()
    expect(sourceJobId({ job_id: null, parts: [] })).toBeNull()
    expect(sourceJobId({ parts: [previewPart('stem-1', 2, `/api/v1/imports/${JOB}/pages/2/preview`)] })).toBeNull()
  })

  it('job_id 为合法 UUID 且与原页预览一致时能退回裁剪：先读修订号再退回，成功后提示', async () => {
    const user = userEvent.setup()
    const flow: string[] = []
    const parts: SourceComparisonPartDto[] = [
      previewPart('stem-1', 2, `/api/v1/imports/${JOB}/pages/2/preview`),
      previewPart('ans-1', 6, `/api/v1/imports/${JOB}/pages/6/preview`),
    ]
    expect(sourceJobId({ job_id: JOB, parts })).toBe(JOB)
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
  it('复用来源可见，显式仅重解析本题携带操作ID且重复点击不会再次提交', async () => {
    const user = userEvent.setup()
    const evidence = { problems: [], reuse: { status: 'whole_reused', reason: null } }
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ split_evidence: evidence, can_reparse: true }))),
      http.post(`${BASE}/question-candidates/:id/reparse`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json(candidate({ version: 2, split_evidence: evidence, can_reparse: true, regeneration_status: 'queued' }))
      }),
    )
    render(<ReviewWorkbench />)
    // 精简后不再有常态说明卡片：入口就是这个按钮本身。
    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    expect(screen.queryByLabelText('题目识别来源')).not.toBeInTheDocument()
    expect(screen.queryByText(/识别来源：/)).not.toBeInTheDocument()
    expect(screen.queryByText(/结构化完成不是正确性证明/)).not.toBeInTheDocument()
    // 材料未就绪前会禁用这些动作，加载完成后才可点。
    await waitFor(() => expect(reparse).toBeEnabled())
    await user.click(reparse)
    const dialog = await screen.findByRole('dialog', { name: '仅重解析本题' })
    expect(await within(dialog).findByText('vision-model')).toBeInTheDocument()
    expect(dialog).toHaveTextContent('最多一次视觉 LLM 调用')
    expect(dialog).toHaveTextContent('24000 字符')
    expect(dialog).toHaveTextContent('32768 tokens')
    expect(dialog).toHaveTextContent('120 秒')
    await user.dblClick(within(dialog).getByRole('button', { name: '确认仅重解析本题' }))
    await waitFor(() => expect(calls.filter(c => c.url.endsWith('/reparse'))).toHaveLength(1))
    const payload = calls.find(c => c.url.endsWith('/reparse'))?.body
    expect(payload).toMatchObject({ version: 1, bundle_hash: BUNDLE, content_hash: CONTENT, configuration_hash: CONFIG })
    expect((payload as { operation_id: string }).operation_id).toMatch(/^[0-9a-f-]{36}$/)
    // 排队后按钮自身表达进度，并挡住重复提交。
    const pending = await screen.findByRole('button', { name: '重解析本题' })
    expect(pending).toBeDisabled()
    expect(pending).toHaveAttribute('aria-busy', 'true')
    expect(pending).toHaveTextContent('重解析中…')
  })

  it('裁框漏源内容只提供退回裁剪，不允许通过重解析假装找回', async () => {
    server.use(http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ can_reparse: true, split_evidence: { problems: ['source_crop_incomplete'], reuse: { status: 'needs_recrop', reason: '确认框切断内容' } } }))))
    render(<ReviewWorkbench />)
    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    expect(reparse).toBeDisabled()
    expect(reparse).toHaveTextContent('重解析本题')
    expect(reparse).not.toHaveAttribute('aria-busy', 'true')
    // 退回裁剪入口仍然可用，这才是这道题该走的路。
    expect(await screen.findByRole('button', { name: '退回裁剪修改' })).toBeEnabled()
  })

  it('后端给出的重解析失败原因由对照栏独立提示，按钮本身仍可再次发起', async () => {
    server.use(http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({
      can_reparse: true,
      split_evidence: { problems: [], reuse: { status: 'reparse_failed', reason: '模型超时' } },
      regeneration_status: 'failed',
      regeneration_error: '模型超时',
    }))))
    render(<ReviewWorkbench />)

    expect(await screen.findByText('重解析失败：模型超时')).toBeVisible()
    const reparse = screen.getByRole('button', { name: '重解析本题' })
    // 材料就绪后才解除 pending 禁用；失败提示本身不改变入口。
    await waitFor(() => expect(reparse).toBeEnabled())
    expect(reparse).not.toHaveAttribute('aria-busy', 'true')
    // 失败提示不是说明卡片，也不改变入口；此时仍然没有任何提交动作。
    expect(calls).toEqual([])
  })

  it('未保存编辑时重解析按钮禁用，保存后恢复可点', async () => {
    const user = userEvent.setup()
    const evidence = { problems: [], reuse: { status: 'whole_reused', reason: null } }
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ can_reparse: true, split_evidence: evidence }))),
      // 保存后的候选仍带着来源证据：入口只随 dirty 变化，不因为一次保存就消失。
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        const body = await request.json() as { stem_text?: string; version?: number }
        calls.push({ method: 'PATCH', url: request.url, body })
        contentHash = NEXT
        return HttpResponse.json(candidate({ version: (body.version ?? 1) + 1, stem_text: body.stem_text, content_hash: NEXT, can_reparse: true, split_evidence: evidence }))
      }),
    )
    render(<ReviewWorkbench />)

    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    // 材料 pending 期间禁用；加载完成后可点，再改 dirty 才重新禁用。
    await waitFor(() => expect(reparse).toBeEnabled())

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
    await user.type(screen.getByLabelText('题干'), '已改')
    expect(screen.getByRole('button', { name: '重解析本题' })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))
    await waitFor(() => expect(screen.getByRole('button', { name: '重解析本题' })).toBeEnabled())
    // 保存本身不发起重解析。
    expect(calls.some((call) => call.url.endsWith('/reparse'))).toBe(false)
  })

  it('单题重解析完成轮询打开新的待审候选，不重复提交或自动批准', async () => {
    const user = userEvent.setup()
    let submitted = false
    const evidence = { problems: [], reuse: { status: 'whole_reused', reason: null } }
    const child = candidate({ id: 'candidate-child', stem_text: '重解析后的题干', can_reparse: true, split_evidence: { problems: [], reuse: { status: 'vision_reparse_completed', reason: '人工单题重解析' } } })
    server.use(
      http.get(`${BASE}/reviews`, () => HttpResponse.json({ items: [{ ...child, id: submitted ? child.id : 'candidate-1', review_route: 'required', paper_id: 'paper-1', paper_title: '原卷' }], total: 1, page: 1, page_size: 20 })),
      http.get(`${BASE}/question-candidates/:id/review-context`, ({ params }) => HttpResponse.json(params.id === child.id
        ? { ...reviewContext(), candidate: child }
        : reviewContext({ can_reparse: true, split_evidence: submitted ? { ...evidence, regeneration: { status: 'completed', candidate_id: child.id } } : evidence, regeneration_status: submitted ? 'completed' : null }))),
      http.post(`${BASE}/question-candidates/:id/reparse`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        submitted = true
        return HttpResponse.json(candidate({ version: 2, can_reparse: true, split_evidence: evidence, regeneration_status: 'queued' }))
      }),
      // 切到重解析产出的新候选后，对照必须跟着新候选 id，否则材料会因身份不一致而一直不就绪。
      http.get(`${BASE}/question-candidates/:id/source-comparison`, ({ params }) => (
        HttpResponse.json({ ...comparison(), candidate_id: String(params.id) })
      )),
    )
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '重解析本题' }))
    await screen.findByText('vision-model')
    await user.click(screen.getByRole('button', { name: '确认仅重解析本题' }))
    expect(await screen.findByText('重解析中…')).toBeInTheDocument()
    // 轮询到完成后切到新的待审候选：题干换成重解析后的内容，按钮回到可再次重解析。
    await waitFor(() => expect(screen.getAllByText('重解析后的题干').length).toBeGreaterThan(0), { timeout: 4000 })
    await waitFor(() => expect(screen.getByRole('button', { name: '重解析本题' })).toBeEnabled(), { timeout: 4000 })
    expect(calls.filter(c => c.url.endsWith('/reparse'))).toHaveLength(1)
    expect(calls.filter(c => c.url.endsWith('/approve'))).toHaveLength(0)
  })

  it('配置冲突必须重新读取确认，网络重投复用同一操作ID', async () => {
    const user = userEvent.setup()
    let previewCalls = 0
    const evidence = { problems: [], reuse: { status: 'whole_reused', reason: null } }
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ can_reparse: true, split_evidence: evidence }))),
      http.get(`${BASE}/question-candidates/:id/reparse-preview`, () => HttpResponse.json(visualPreview(previewCalls++ ? NEXT : CONFIG))),
      http.post(`${BASE}/question-candidates/:id/reparse`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        if (calls.length === 1) return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: '配置已经改变' } }, { status: 409 })
        if (calls.length === 2) return HttpResponse.error()
        return HttpResponse.json(candidate({ version: 2, can_reparse: true, split_evidence: evidence, regeneration_status: 'queued' }))
      }),
    )
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '重解析本题' }))
    await screen.findByText('vision-model')
    await user.click(screen.getByRole('button', { name: '确认仅重解析本题' }))
    const dialog = screen.getByRole('dialog', { name: '仅重解析本题' })
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('重新读取')
    expect(within(dialog).getByRole('button', { name: '确认仅重解析本题' })).toBeDisabled()
    await user.click(within(dialog).getByRole('button', { name: '重新读取配置' }))
    await within(dialog).findByText('vision-model')
    await user.click(within(dialog).getByRole('button', { name: '确认仅重解析本题' }))
    await waitFor(() => expect(within(dialog).getByRole('button', { name: '确认仅重解析本题' })).toBeEnabled())
    await user.click(within(dialog).getByRole('button', { name: '确认仅重解析本题' }))
    await waitFor(() => expect(calls).toHaveLength(3))
    const payloads = calls.map(call => call.body as { operation_id: string; configuration_hash: string })
    expect(new Set(payloads.map(payload => payload.operation_id)).size).toBe(1)
    expect(payloads.map(payload => payload.configuration_hash)).toEqual([CONFIG, NEXT, NEXT])
  })

  it('重解析确认期间快捷键不批准也不切题', async () => {
    const user = userEvent.setup()
    server.use(http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ can_reparse: true, split_evidence: { reuse: { status: 'whole_reused' } } }))))
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '重解析本题' }))
    await screen.findByText('vision-model')
    fireEvent.keyDown(window, { key: 'Enter', ctrlKey: true })
    fireEvent.keyDown(window, { key: 'j' })
    expect(screen.getByRole('dialog', { name: '仅重解析本题' })).toBeInTheDocument()
    expect(calls).toHaveLength(0)
  })

  it('组卷网来源无 reuse 证据时也展示重解析本题并可提交单题视觉重解析', async () => {
    const user = userEvent.setup()
    const evidence = { pipeline_version: 'zjw-question-llm-v1', source_type: 'zjw_question', problems: [] }
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ split_evidence: evidence, can_reparse: true }))),
      http.post(`${BASE}/question-candidates/:id/reparse`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json(candidate({ version: 2, split_evidence: evidence, can_reparse: true, regeneration_status: 'queued' }))
      }),
    )
    render(<ReviewWorkbench />)
    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    await waitFor(() => expect(reparse).toBeEnabled())
    await user.click(reparse)
    const dialog = await screen.findByRole('dialog', { name: '仅重解析本题' })
    expect(dialog).toHaveTextContent('直接读取本题已采集的原图材料')
    expect(await within(dialog).findByText('vision-model')).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: '确认仅重解析本题' }))
    await waitFor(() => expect(calls.filter(c => c.url.endsWith('/reparse'))).toHaveLength(1))
    expect(await screen.findByRole('button', { name: '重解析本题' })).toHaveTextContent('重解析中…')
  })

  it('POST 重放直接返回 completed 与新候选 ID 时自动切换到新待审版本', async () => {
    const user = userEvent.setup()
    const evidence = { pipeline_version: 'zjw-question-llm-v1', source_type: 'zjw_question', problems: [] }
    const child = candidate({ id: 'candidate-child-replay', stem_text: '重放后切入的新题干', split_evidence: evidence, can_reparse: true })
    let replayed = false
    server.use(
      http.get(`${BASE}/reviews`, () => HttpResponse.json({ items: [{ ...child, id: replayed ? child.id : 'candidate-1', review_route: 'required', paper_id: 'paper-1', paper_title: '原卷' }], total: 1, page: 1, page_size: 20 })),
      http.get(`${BASE}/question-candidates/:id/review-context`, ({ params }) => HttpResponse.json(params.id === child.id
        ? { ...reviewContext(), candidate: child }
        : reviewContext({ split_evidence: evidence, can_reparse: true }))),
      http.post(`${BASE}/question-candidates/:id/reparse`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        replayed = true
        return HttpResponse.json(candidate({
          version: 2,
          split_evidence: { ...evidence, regeneration: { status: 'completed', candidate_id: child.id } },
          regeneration_status: 'completed',
          can_reparse: true,
        }))
      }),
      http.get(`${BASE}/question-candidates/:id/source-comparison`, ({ params }) => (
        HttpResponse.json({ ...comparison(), candidate_id: String(params.id) })
      )),
    )
    render(<ReviewWorkbench />)
    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    await waitFor(() => expect(reparse).toBeEnabled())
    await user.click(reparse)
    const dialog = await screen.findByRole('dialog', { name: '仅重解析本题' })
    await within(dialog).findByText('vision-model')
    await user.click(within(dialog).getByRole('button', { name: '确认仅重解析本题' }))
    await waitFor(() => expect(screen.getAllByText('重放后切入的新题干').length).toBeGreaterThan(0))
  })

  it('人工 PDF 恢复来源不显示重解析本题按钮', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ split_evidence: { source_type: 'pdf_manual', problems: [] }, can_reparse: false }))),
    )
    render(<ReviewWorkbench />)
    await screen.findByRole('heading', { name: '原题对照' })
    expect(screen.queryByRole('button', { name: '重解析本题' })).not.toBeInTheDocument()
  })

  it('连续编辑后用 Ctrl+Enter 保存不会丢掉后续输入', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
    const stem = screen.getByLabelText('题干')
    await user.type(stem, '第一处')
    // 第二次输入不再改变 dirty 布尔量，快捷键 effect 不会重跑（Object.is(true, true)）；
    // 处理器若闭包了旧草稿，这里就会把「第二处」静默丢掉。
    await user.type(stem, '第二处')

    fireEvent.keyDown(window, { key: 'Enter', ctrlKey: true })

    await waitFor(() => expect(calls.some((call) => call.method === 'PATCH')).toBe(true))
    const body = calls.find((call) => call.method === 'PATCH')?.body as { stem_text?: string }
    expect(body.stem_text).toBe('已知集合 A…第一处第二处')
  })

  it('未分类多余配图可在编辑中移除并撤销，保存时不带只读归因且支持保存后恢复', async () => {
    const user = userEvent.setup()
    const artifactId = '11111111-1111-4111-8111-111111111111'
    const fig = {
      artifact_id: artifactId,
      path: `/api/v1/question-candidates/candidate-1/figures/${artifactId}`,
      role: null as null,
    }
    let currentCandidate = candidate({
      figures: [fig],
      split_evidence: {
        pipeline_version: 'zjw-question-llm-v1',
        source_type: 'zjw_question',
        problems: ['figure_asset_uncertain'],
      },
    })
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({ ...reviewContext(), candidate: currentCandidate })),
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, () => new HttpResponse(new Blob(['watermark'], { type: 'image/png' }))),
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        const body = await request.json() as { figures?: Array<Record<string, unknown>>; version?: number }
        calls.push({ method: 'PATCH', url: request.url, body })
        contentHash = NEXT
        const savedFigures = (body.figures ?? []).map((item) => (
          item.excluded === true
            ? { ...item, excluded: true, excluded_origin: 'manual', excluded_reason: item.excluded_reason ?? '多余配图' }
            : { artifact_id: item.artifact_id, path: item.path, role: item.role ?? null }
        ))
        currentCandidate = candidate({
          ...currentCandidate,
          version: (body.version ?? 1) + 1,
          content_hash: NEXT,
          figures: savedFigures,
        })
        return HttpResponse.json(currentCandidate)
      }),
    )

    render(<ReviewWorkbench />)
    expect(await screen.findByText(/未分类配图 1 张/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '编辑题目' }))

    const removeBtn = await screen.findByRole('button', { name: '移除题图 1' })
    await user.click(removeBtn)
    expect(screen.queryByText(/未分类配图 1 张/)).not.toBeInTheDocument()
    expect(screen.getByText(/已移除的多余配图/)).toBeInTheDocument()
    expect(screen.getByText(/人工移除 · 尚未保存/)).toBeInTheDocument()

    // 保存前撤销移除，恢复未分类提示且可重新编辑。
    await user.click(screen.getByRole('button', { name: '撤销移除题图 1' }))
    expect(screen.getByText(/未分类配图 1 张/)).toBeInTheDocument()
    expect(screen.queryByText(/已移除的多余配图/)).not.toBeInTheDocument()

    // 再次移除并保存：发送 excluded: true，不带只读 excluded_origin。
    await user.click(screen.getByRole('button', { name: '移除题图 1' }))
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(calls.filter((call) => call.method === 'PATCH')).toHaveLength(1))
    const patchBody = calls.find((call) => call.method === 'PATCH')?.body as { figures: Array<Record<string, unknown>> }
    expect(patchBody.figures).toHaveLength(1)
    expect(patchBody.figures[0]).toMatchObject({ artifact_id: artifactId, excluded: true, excluded_reason: '多余配图' })
    expect(patchBody.figures[0]).not.toHaveProperty('excluded_origin')

    // 保存后按钮变为“恢复此图”，点击并通过审核。
    expect(await screen.findByRole('button', { name: '恢复题图 1' })).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '恢复题图 1' }))
    expect(screen.getByText(/未分类配图 1 张/)).toBeInTheDocument()
  })

})
