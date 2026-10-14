// 模块职责：前端自动化测试（frontend/tests/unit/review-source-actions.test.tsx）。

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SourceComparisonPartDto } from '@/lib/api'
import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import { reviewTokens, sourceJobId } from '@/features/reviews/sourceReview'
import { installFailedImageDecode, restoreImageDecode } from '../helpers/image-decode'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BUNDLE = 'a'.repeat(64)
const CONTENT = 'b'.repeat(64)
const NEXT = 'c'.repeat(64)
const CONFIG = 'd'.repeat(64)
const visualPreview = (hash = CONFIG) => ({ available: true, reason: null, configuration_hash: hash, purpose: 'question_extract_vision', model_name: 'vision-model', process_policy_version: 3, parameters: { max_input_chars: 24000, max_output_tokens: 32768, timeout_seconds: 120, max_attempts: 1 } })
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
    const pdf = details ? screen.getByTitle('逐题材料 PDF') : null
    const pdfUrl = pdf?.getAttribute('src')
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
    const optionFields = within(editor).getAllByRole('textbox')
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

    await screen.findByRole('img', { name: '原题 · 题面' })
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

    await screen.findByRole('img', { name: '原题 · 题面' })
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
  it('复用来源可见，显式仅重解析本题携带操作ID且重复点击不会再次提交', async () => {
    const user = userEvent.setup()
    const evidence = { problems: [], reuse: { status: 'whole_reused', reason: null } }
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ split_evidence: evidence }))),
      http.post(`${BASE}/question-candidates/:id/reparse`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json(candidate({ version: 2, split_evidence: evidence, regeneration_status: 'queued' }))
      }),
    )
    render(<ReviewWorkbench />)
    // 精简后不再有常态说明卡片：入口就是这个按钮本身。
    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    expect(screen.queryByLabelText('题目识别来源')).not.toBeInTheDocument()
    expect(screen.queryByText(/识别来源：/)).not.toBeInTheDocument()
    expect(screen.queryByText(/结构化完成不是正确性证明/)).not.toBeInTheDocument()
    expect(reparse).toBeEnabled()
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
    server.use(http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ split_evidence: { problems: ['source_crop_incomplete'], reuse: { status: 'needs_recrop', reason: '确认框切断内容' } } }))))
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
      split_evidence: { problems: [], reuse: { status: 'reparse_failed', reason: '模型超时' } },
      regeneration_status: 'failed',
      regeneration_error: '模型超时',
    }))))
    render(<ReviewWorkbench />)

    expect(await screen.findByText('重解析失败：模型超时')).toBeVisible()
    const reparse = screen.getByRole('button', { name: '重解析本题' })
    expect(reparse).toBeEnabled()
    expect(reparse).not.toHaveAttribute('aria-busy', 'true')
    // 失败提示不是说明卡片，也不改变入口；此时仍然没有任何提交动作。
    expect(calls).toEqual([])
  })

  it('未保存编辑时重解析按钮禁用，保存后恢复可点', async () => {
    const user = userEvent.setup()
    const evidence = { problems: [], reuse: { status: 'whole_reused', reason: null } }
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ split_evidence: evidence }))),
      // 保存后的候选仍带着来源证据：入口只随 dirty 变化，不因为一次保存就消失。
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        const body = await request.json() as { stem_text?: string; version?: number }
        calls.push({ method: 'PATCH', url: request.url, body })
        contentHash = NEXT
        return HttpResponse.json(candidate({ version: (body.version ?? 1) + 1, stem_text: body.stem_text, content_hash: NEXT, split_evidence: evidence }))
      }),
    )
    render(<ReviewWorkbench />)

    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    expect(reparse).toBeEnabled()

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
    const child = candidate({ id: 'candidate-child', stem_text: '重解析后的题干', split_evidence: { problems: [], reuse: { status: 'vision_reparse_completed', reason: '人工单题重解析' } } })
    server.use(
      http.get(`${BASE}/reviews`, () => HttpResponse.json({ items: [{ ...child, id: submitted ? child.id : 'candidate-1', review_route: 'required', paper_id: 'paper-1', paper_title: '原卷' }], total: 1, page: 1, page_size: 20 })),
      http.get(`${BASE}/question-candidates/:id/review-context`, ({ params }) => HttpResponse.json(params.id === child.id
        ? { ...reviewContext(), candidate: child }
        : reviewContext({ split_evidence: submitted ? { ...evidence, regeneration: { status: 'completed', candidate_id: child.id } } : evidence, regeneration_status: submitted ? 'completed' : null }))),
      http.post(`${BASE}/question-candidates/:id/reparse`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        submitted = true
        return HttpResponse.json(candidate({ version: 2, split_evidence: evidence, regeneration_status: 'queued' }))
      }),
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
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ split_evidence: evidence }))),
      http.get(`${BASE}/question-candidates/:id/reparse-preview`, () => HttpResponse.json(visualPreview(previewCalls++ ? NEXT : CONFIG))),
      http.post(`${BASE}/question-candidates/:id/reparse`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        if (calls.length === 1) return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: '配置已经改变' } }, { status: 409 })
        if (calls.length === 2) return HttpResponse.error()
        return HttpResponse.json(candidate({ version: 2, split_evidence: evidence, regeneration_status: 'queued' }))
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
    server.use(http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext({ split_evidence: { reuse: { status: 'whole_reused' } } }))))
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '重解析本题' }))
    await screen.findByText('vision-model')
    fireEvent.keyDown(window, { key: 'Enter', ctrlKey: true })
    fireEvent.keyDown(window, { key: 'j' })
    expect(screen.getByRole('dialog', { name: '仅重解析本题' })).toBeInTheDocument()
    expect(calls).toHaveLength(0)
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

})
