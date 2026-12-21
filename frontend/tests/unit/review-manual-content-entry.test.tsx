// 模块职责：前端自动化测试（frontend/tests/unit/review-manual-content-entry.test.tsx）。

import { screen, waitFor } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import { clearSourceMaterialCache } from '@/features/reviews/sourceMaterialCache'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BUNDLE = 'a'.repeat(64)
const CONTENT = 'b'.repeat(64)
const NEXT = 'c'.repeat(64)
const JOB = '3f1a6c2e-5b47-4c9d-9f0a-1c2d3e4f5a6b'

type SourceType = 'pdf_manual' | 'zjw_question'

function candidate(overrides: Record<string, unknown> = {}, sourceType: SourceType = 'pdf_manual') {
  return {
    id: 'candidate-manual-1',
    status: 'review_required',
    question_type: 'unknown',
    stem_text: '',
    options_json: null,
    answer_text: null,
    solution_text: null,
    formulas: null,
    figures: [],
    content_fingerprint: 'd'.repeat(64),
    embedding_status: 'ready',
    version: 1,
    hard_gate_failed: true,
    duplicate_of_question_id: null,
    question_no: '1',
    page_range: { start: 1, end: 1 },
    markdown_span: null,
    block_ids: null,
    split_evidence: {
      source_type: sourceType,
      pipeline_version: sourceType === 'zjw_question' ? 'zjw-question-llm-v1' : 'mineru-region-v1',
      ...(sourceType === 'zjw_question' ? { recognition_failure: { schema: 'zjw-question-response-v1', code: 'ZJW_QUESTION_RESPONSE_INVALID' } } : {}),
      manual_content_required: true,
      requires_human_review: true,
      problems: ['missing_stem'],
      materials: { crop_pdf_sha256: 'e'.repeat(64), image_sha256: ['1'.repeat(64)] },
    },
    duplicate_evidence: null,
    bundle_hash: BUNDLE,
    content_hash: CONTENT,
    ...overrides,
  }
}

function context(contentHash = CONTENT, overrides: Record<string, unknown> = {}, sourceType: SourceType = 'pdf_manual') {
  return {
    candidate: candidate({ content_hash: contentHash, ...overrides }, sourceType),
    paper: { id: 'paper-1', paper_title: '2026年徐汇期末', standard_file_id: null },
    formal_question: null,
    source: { page_range: { start: 1, end: 1 }, markdown_span: null, block_ids: null },
    relation_id: null,
  }
}

function comparison(contentHash = CONTENT, version = contentHash === NEXT ? 2 : 1, sourceType: SourceType = 'pdf_manual') {
  const localPdf = sourceType === 'pdf_manual'
  return {
    source_type: sourceType,
    candidate_id: 'candidate-manual-1',
    version,
    question_key: 'manualq1',
    bundle_hash: BUNDLE,
    content_hash: contentHash,
    input_fingerprint: 'f'.repeat(64),
    region_revision: localPdf ? 2 : null,
    bound_region_revision: localPdf ? 2 : null,
    crop_pdf_path: localPdf ? '/api/v1/question-candidates/candidate-manual-1/source-materials/pdf' : null,
    crop_pdf_sha256: localPdf ? 'e'.repeat(64) : null,
    parts: [{
      part_id: 'manualpart1',
      role: localPdf ? 'question' : 'stem',
      page_no: localPdf ? 1 : null,
      rect: localPdf ? [80, 100, 700, 250] : null,
      image_sha256: '1'.repeat(64),
      image_path: '/api/v1/question-candidates/candidate-manual-1/source-materials/parts/manualpart1',
      page_preview_path: localPdf ? `/api/v1/imports/${JOB}/pages/1/preview` : null,
    }],
    field_refs: { stem_markdown: ['manualpart1'], answer: [], solution: [] },
    figure_assets: [],
    answer_state: 'source_absent',
    solution_state: 'not_selected',
  }
}

describe.each<SourceType>(['pdf_manual', 'zjw_question'])('%s 待补录候选的编辑与批准门禁', (sourceType) => {
  const calls: Array<{ method: string; url: string; body: unknown }> = []
  let contentHash = CONTENT
  let version = 1

  beforeEach(() => {
    contentHash = CONTENT
    version = 1
    calls.length = 0
    clearSourceMaterialCache()
    if (typeof URL.createObjectURL !== 'function') URL.createObjectURL = () => ''
    if (typeof URL.revokeObjectURL !== 'function') URL.revokeObjectURL = () => {}
    let serial = 0
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:manual-${serial++}`)
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    server.use(
      http.get(`${BASE}/reviews`, () => HttpResponse.json({
        items: [{
          id: 'candidate-manual-1',
          review_route: 'required',
          status: 'review_required',
          question_type: 'unknown',
          stem_text: '',
          question_no: '1',
          paper_id: 'paper-1',
          paper_title: '2026年徐汇期末',
          question_id: null,
          quality_status: null,
          version,
          manual_content_required: true,
        }],
        total: 1,
        page: 1,
        page_size: 20,
      })),
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(
        context(contentHash, { version, stem_text: version > 1 ? '人工补录的题干' : '', question_type: version > 1 ? 'choice' : 'unknown' }, sourceType),
      )),
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison(contentHash, version, sourceType))),
      http.get(`${BASE}/question-candidates/:id/source-materials/pdf`, () => new HttpResponse(new Blob(['pdf']))),
      http.get(`${BASE}/question-candidates/:id/source-materials/parts/:partId`, () => new HttpResponse(new Blob(['png']))),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, () => new HttpResponse(new Blob(['page']))),
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        const body = await request.json() as { stem_text?: string; question_type?: string; version?: number }
        calls.push({ method: 'PATCH', url: request.url, body })
        contentHash = NEXT
        version = (body.version ?? 1) + 1
        return HttpResponse.json(candidate({
          version,
          content_hash: NEXT,
          stem_text: body.stem_text ?? '',
          question_type: body.question_type ?? 'unknown',
          split_evidence: {
            ...candidate({}, sourceType).split_evidence,
            manual_content_required: false,
          },
        }, sourceType))
      }),
      http.post(`${BASE}/question-candidates/:id/approve`, async ({ request }) => {
        calls.push({ method: 'POST', url: request.url, body: await request.json() })
        return HttpResponse.json({ candidate_id: 'candidate-manual-1', status: 'approved', formal_question: null })
      }),
    )
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('英语待补录题不预选题型，选择笔试类别后连同原始材料摘要一起保存', async () => {
    const user = userEvent.setup()
    const initial = context(CONTENT, { stem_text: 'Translate this sentence.' }, sourceType)
    server.use(http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json({
      ...initial, paper: { ...initial.paper, subject: 'english' },
    })))
    render(<ReviewWorkbench initialPaperId="paper-1" onExit={vi.fn()} />)
    const select = await screen.findByRole('combobox', { name: /英语笔试题型/ })
    expect(select).toHaveValue('')
    expect(screen.queryByRole('option', { name: /听力|口语/ })).toBeNull()
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
    await user.selectOptions(select, 'translation')
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls[0]).toMatchObject({
      method: 'PATCH', body: {
        english_question_kind: 'translation', question_type: 'subjective',
        bundle_hash: BUNDLE, content_hash: CONTENT, stem_text: 'Translate this sentence.',
      },
    })
  })

  it('默认展开编辑；材料就绪且题型未知时按钮与快捷键都不能批准；补录保存只走 PATCH', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId="paper-1" onExit={vi.fn()} />)

    // 待补录候选默认进入编辑态，不需要再点“编辑题目”。
    await screen.findByText('待人工补录')
    await user.click(await screen.findByRole('button', { name: '编辑题干源码' }))
    const stem = screen.getByLabelText('题干')
    expect(stem).toHaveValue('')

    const approve = screen.getByRole('button', { name: '通过并保存' })
    const save = screen.getByRole('button', { name: '保存修改' })
    expect(approve).toBeDisabled()
    expect(save).toBeDisabled()

    await user.type(stem, '人工对照原页补录的题干')
    expect(approve).toBeDisabled()
    // 阻断原因来自人工恢复题的题型，而不是材料未就绪。
    expect(screen.getAllByRole('status').map((node) => node.textContent).join('\n')).toContain('人工恢复题的题型尚未确认')

    // 未适配的视觉入口（仅重解析本题）在人工来源上不出现。
    expect(screen.queryByRole('button', { name: /重新解析/ })).toBeNull()
    // 保存语义与向量刷新说明对用户可见。
    expect(screen.getByText(/可能触发向量刷新/)).toBeInTheDocument()

    // 第一次 Ctrl+Enter 只保存（草稿脏），不批准。
    await user.keyboard('{Control>}{Enter}{/Control}')
    await waitFor(() => expect(calls.filter((call) => call.method === 'PATCH')).toHaveLength(1))
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(0)

    // 保存后草稿已落库但题型仍是 unknown：快捷键与按钮都不得批准，也不重复保存。
    await waitFor(() => expect(screen.getByRole('button', { name: '保存修改' })).toBeEnabled())
    await user.keyboard('{Control>}{Enter}{/Control}')
    await user.click(approve)
    expect(calls.filter((call) => call.method === 'PATCH')).toHaveLength(1)
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(0)

    // 选已知题型后保存：只发 PATCH，不自动批准。
    await user.selectOptions(screen.getByLabelText('题型'), 'choice')
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(calls.filter((call) => call.method === 'PATCH')).toHaveLength(2))
    const lastPatch = calls.filter((call) => call.method === 'PATCH').at(-1)?.body as { stem_text?: string; question_type?: string }
    expect(lastPatch.stem_text).toBe('人工对照原页补录的题干')
    expect(lastPatch.question_type).toBe('choice')
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(0)
    // 题型确认后材料门禁已就绪，批准按钮才可用；保存本身仍未批准。
    await waitFor(() => expect(screen.getByRole('button', { name: '通过并保存' })).toBeEnabled())
  })
})
