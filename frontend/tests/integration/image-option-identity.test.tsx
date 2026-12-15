// 模块职责：前端自动化测试（frontend/tests/integration/image-option-identity.test.tsx）。

import { screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import type { CandidateDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BUNDLE = 'a'.repeat(64)
const CONTENT = 'b'.repeat(64)
const NEXT = 'c'.repeat(64)
const JOB = '3f1a6c2e-5b47-4c9d-9f0a-1c2d3e4f5a6b'
const MISSING_ASSET = '这条题图没有 artifact_id，缺少可核对的资产：请在来源 PDF 中查看题图'

/** 真实第 2 题形态：A–D 四个空文本纯图选项。 */
const Q2_OPTION_ENTRIES = [
  { label: 'A', text: '' },
  { label: 'B', text: '' },
  { label: 'C', text: '' },
  { label: 'D', text: '' },
]

const figurePath = (candidateId: string, n: number) => `/api/v1/question-candidates/${candidateId}/figures/artifact-${n}`

function stemFigures(candidateId: string, count: number, extra: Array<Record<string, unknown>> = []) {
  const figures = Array.from({ length: count }, (_, index) => ({
    artifact_id: `artifact-${index + 1}`,
    path: figurePath(candidateId, index + 1),
    role: 'stem',
  }))
  return [...figures, ...extra]
}

function candidate(overrides: Record<string, unknown> = {}): CandidateDto {
  return {
    id: 'candidate-1',
    status: 'review_required',
    question_type: 'choice',
    stem_text: '如图，四个选项各对应一张图像。',
    options_json: { options: Q2_OPTION_ENTRIES },
    answer_text: null,
    solution_text: null,
    formulas: null,
    figures: stemFigures('candidate-1', 4),
    content_fingerprint: 'd'.repeat(64),
    embedding_status: 'ready',
    version: 1,
    hard_gate_failed: true,
    duplicate_of_question_id: null,
    question_no: '2',
    page_range: { start: 1, end: 1 },
    markdown_span: { start: 0, end: 20 },
    block_ids: ['block-1'],
    split_evidence: { problems: [] },
    duplicate_evidence: null,
    bundle_hash: BUNDLE,
    content_hash: CONTENT,
    ...overrides,
  } as CandidateDto
}

function reviewItem(id = 'candidate-1', version = 1) {
  return {
    id,
    review_route: 'required',
    status: 'review_required',
    question_type: 'choice',
    stem_text: '如图，四个选项各对应一张图像。',
    question_no: '2',
    paper_id: 'paper-1',
    paper_title: '2026年徐汇期末',
    question_id: null,
    quality_status: null,
    version,
  }
}

function reviewContext(candidatePayload: CandidateDto, presentation: Record<string, unknown> | null = null) {
  return {
    candidate: candidatePayload,
    paper: { id: 'paper-1', paper_title: '2026年徐汇期末', standard_file_id: null, source_url: null },
    formal_question: null,
    source: { page_range: { start: 1, end: 1 }, markdown_span: { start: 0, end: 20 }, block_ids: ['block-1'] },
    relation_id: null,
    ...(presentation === null ? {} : { presentation }),
  }
}

const q2Presentation = {
  markdown: '',
  stem_text: '如图，四个选项各对应一张图像。',
  options: [],
  option_entries: Q2_OPTION_ENTRIES,
  question_type: 'choice',
}

const comparison = {
  candidate_id: 'candidate-1',
  version: 1,
  question_key: 'q0002',
  bundle_hash: BUNDLE,
  content_hash: CONTENT,
  input_fingerprint: 'f'.repeat(64),
  region_revision: 4,
  bound_region_revision: 4,
  crop_pdf_path: `${BASE}/question-candidates/candidate-1/source-materials/pdf`,
  crop_pdf_sha256: 'e'.repeat(64),
  parts: [
    {
      part_id: 'stem-1',
      role: 'question',
      page_no: 2,
      rect: [10, 20, 400, 300],
      image_sha256: '1'.repeat(64),
      image_path: `${BASE}/question-candidates/candidate-1/source-materials/parts/stem-1`,
      page_preview_path: `/api/v1/imports/${JOB}/pages/2/preview`,
    },
  ],
  field_refs: { stem_markdown: ['stem-1'], answer: [], solution: [] },
  figure_assets: [],
  answer_state: 'source_absent',
  solution_state: 'not_selected',
}

describe('图像选项身份全链路', () => {
  const patches: Array<Record<string, unknown>> = []
  const approvals: Array<Record<string, unknown>> = []
  let savedCandidate: CandidateDto = candidate()

  beforeEach(() => {
    patches.length = 0
    approvals.length = 0
    savedCandidate = candidate()
    if (typeof URL.createObjectURL !== 'function') URL.createObjectURL = () => ''
    if (typeof URL.revokeObjectURL !== 'function') URL.revokeObjectURL = () => {}
    let serial = 0
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:figure-${serial++}`)
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    server.use(
      http.get(`${BASE}/reviews`, () => HttpResponse.json({ items: [reviewItem()], total: 1, page: 1, page_size: 20 })),
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext(savedCandidate, q2Presentation))),
      http.get(`${BASE}/question-candidates/:id/reparse-preview`, () => HttpResponse.json({
        available: true, reason: null, configuration_hash: '9'.repeat(64), purpose: 'question_secondary_review',
        model_name: 'vision-model', process_policy_version: 3,
        parameters: { max_input_chars: 24000, max_output_tokens: 32768, timeout_seconds: 120, max_attempts: 1 },
      })),
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json({
        ...comparison, version: savedCandidate.version, content_hash: savedCandidate.content_hash,
      })),
      http.get(`${BASE}/question-candidates/:id/source-materials/pdf`, () => new HttpResponse(new Blob(['pdf']))),
      http.get(`${BASE}/question-candidates/:id/source-materials/parts/:partId`, () => new HttpResponse(new Blob(['png']))),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, () => new HttpResponse(new Blob(['page']))),
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, () => new HttpResponse(new Blob(['figure'], { type: 'image/png' }))),
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        const body = await request.json() as Record<string, unknown>
        patches.push(body)
        savedCandidate = {
          ...savedCandidate,
          version: savedCandidate.version + 1,
          content_hash: NEXT,
          ...(Array.isArray(body.figures) ? { figures: body.figures as CandidateDto['figures'] } : {}),
          ...(body.options_json !== undefined ? { options_json: body.options_json } : {}),
        }
        return HttpResponse.json(savedCandidate)
      }),
      http.post(`${BASE}/question-candidates/:id/approve`, async ({ request }) => {
        approvals.push(await request.json() as Record<string, unknown>)
        savedCandidate = { ...savedCandidate, status: 'approved' }
        return HttpResponse.json({
          id: 'question-1', question_number: 2, question_type: 'choice', stem_text: savedCandidate.stem_text,
          options_json: savedCandidate.options_json, answer_text: null, solution_text: null,
          quality_status: 'active', version: 1,
        })
      }),
    )
  })

  async function renderReprintReview() {
    const user = userEvent.setup()
    const originals = Q2_OPTION_ENTRIES.map(({ label }, index) => ({
      artifact_id: `artifact-${index + 1}`, path: figurePath('candidate-1', index + 1), role: 'stem', option_label: index < 2 ? null : label,
    }))
    const figures = [
      ...originals,
      { artifact_id: 'artifact-5', path: figurePath('candidate-1', 5), role: 'solution' },
      { artifact_id: 'artifact-6', path: figurePath('candidate-1', 6), role: 'solution',
        duplicate_of: 'artifact-1', duplicate_reason: '解析重复印刷，不含新增标注', duplicate_origin: 'ai' },
    ]
    savedCandidate = candidate({
      figures, notes_text: '已有人工备注', options_json: { options: Q2_OPTION_ENTRIES.map((entry, index) => index < 2 ? { ...entry, text: entry.label } : entry) },
      ai_review: { status: 'needs_review', post_repair_verification: {
        triggered: true, verified: false, reasons: ['figure_exclusions'], issues: [],
      } },
      split_evidence: {
        pipeline_version: 'mineru-region-v1',
        problems: ['reprint_unresolved'],
        figure_refs: figures.map((figure, index) => ({
          artifact_id: figure.artifact_id, figure_id: `f${index}`, source_part_id: index < 4 ? 'stem' : 'explanation',
        })),
        part_refs: [{ part_id: 'stem', page_no: 1 }, { part_id: 'explanation', page_no: 20 }],
      },
    })
    render(<ReviewWorkbench />)
    const panel = within(await screen.findByLabelText('候选题编辑'))
    return { user, panel, figures, originals }
  }

  it('跨页原图对比与撤销不直接保存；切换保留图后须重新确认', async () => {
    const { user, panel } = await renderReprintReview()
    expect(panel.getByText(/疑似重复印刷的题干/)).toBeVisible()
    expect(panel.getByRole('region', { name: '待核对的配图' })).toHaveTextContent('尚未确认具体图对，请逐图核对第 1、20 页的配图。')
    expect(panel.getByLabelText('题干配图数')).toHaveTextContent('配图 4 张')
    expect(panel.getByLabelText('解析配图数')).toHaveTextContent('配图 1 张')
    expect(panel.getByText('答案与解析').closest('details')).toHaveAttribute('open')
    expect(panel.getByText('已排除的重复内容').closest('details')).not.toHaveAttribute('open')
    await user.click(await panel.findByRole('button', { name: '题图 5 对比原图' }))
    const dialog = within(screen.getByRole('dialog', { name: '对比原图' }))
    const select = dialog.getByRole('combobox', { name: '选择保留图' })
    expect(within(select).queryByRole('option', { name: /题图 [56]/ })).not.toBeInTheDocument()
    await user.selectOptions(select, 'artifact-1')
    expect(dialog.getByRole('img', { name: /题图 1.*第 1 页/ })).toHaveAttribute('src', expect.stringMatching(/^blob:/))
    expect(dialog.getByRole('img', { name: /题图 5.*第 20 页/ })).toHaveAttribute('src', expect.stringMatching(/^blob:/))
    await user.type(dialog.getByLabelText('排除理由'), '原图重印')
    expect(dialog.getByRole('button', { name: '标记为重复图' })).toBeDisabled()
    await user.click(dialog.getByRole('checkbox'))
    await user.selectOptions(select, 'artifact-2')
    expect(dialog.getByRole('checkbox')).not.toBeChecked()
    expect(dialog.getByLabelText('排除理由')).toHaveValue('')
    await user.type(dialog.getByLabelText('排除理由'), '题干原图重印')
    await user.click(dialog.getByRole('checkbox'))
    await user.click(dialog.getByRole('button', { name: '标记为重复图' }))
    expect(panel.getByLabelText('解析配图数')).toHaveTextContent('配图 0 张')
    expect(panel.queryByLabelText('解析配图')).not.toBeInTheDocument()
    expect(patches).toHaveLength(0)
    await user.click(panel.getByText('已排除的重复内容'))
    expect(panel.getByText(/AI 排除/)).toBeVisible()
    expect(panel.getByText(/保留：题图 1 · 第 1 页/)).toBeVisible()
    expect(panel.getByText(/解析重复印刷，不含新增标注/)).toBeVisible()
    await user.click(panel.getByRole('button', { name: '撤销排除题图 5' }))
    expect(panel.getByLabelText('解析配图数')).toHaveTextContent('配图 1 张')
  })

  it('只读比对已排除图，不能串联排除、借用其他归属的原图', async () => {
    const { user, panel } = await renderReprintReview()
    await user.click(panel.getByText('已排除的重复内容'))
    await user.click(await panel.findByRole('button', { name: '题图 6 对比原图' }))
    let dialog = within(screen.getByRole('dialog', { name: '对比原图' }))
    expect(dialog.getAllByRole('img')).toHaveLength(2)
    expect(dialog.queryByRole('combobox')).not.toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: '关闭' }))
    // 允许目视比较，但不能让选项 C 改用其他选项的图。
    expect(panel.queryByRole('button', { name: '题图 3 标记为重复图' })).not.toBeInTheDocument()
    await user.click(panel.getByRole('button', { name: '题图 3 对比原图' }))
    dialog = within(screen.getByRole('dialog', { name: '对比原图' }))
    await user.selectOptions(dialog.getByRole('combobox'), 'artifact-4')
    expect(dialog.getByText(/只能保留同一选项的题干图/)).toBeVisible()
    expect(dialog.queryByRole('button', { name: '标记为重复图' })).not.toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: '关闭' }))
    await user.click(panel.getByRole('button', { name: '题图 1 对比原图' }))
    dialog = within(screen.getByRole('dialog', { name: '对比原图' }))
    expect(dialog.getByText(/请先恢复那些重复图/)).toBeVisible()
    expect(dialog.queryByRole('button', { name: '标记为重复图' })).not.toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: '关闭' }))
    await user.click(panel.getByRole('button', { name: '题图 2 对比原图' }))
    dialog = within(screen.getByRole('dialog'))
    await user.selectOptions(dialog.getByRole('combobox'), 'artifact-5')
    expect(dialog.getByText(/排除题干图时必须保留/)).toBeVisible()
    await user.selectOptions(dialog.getByRole('combobox'), 'artifact-3')
    expect(dialog.getByText(/普通配图不能使用选项图/)).toBeVisible()
    expect(dialog.queryByRole('button', { name: '标记为重复图' })).not.toBeInTheDocument()
    expect(patches).toHaveLength(0)
  })

  it('排除、恢复后修改归属时保留人工备注、其他图片的绑定和最新摘要；只提交可写字段', async () => {
    const { user, panel, originals, figures } = await renderReprintReview()
    await user.click(await panel.findByRole('button', { name: '题图 5 标记为重复图' }))
    const dialog = within(screen.getByRole('dialog', { name: '标记为重复图' }))
    await user.selectOptions(dialog.getByRole('combobox'), 'artifact-2')
    await user.type(dialog.getByLabelText('排除理由'), '题干原图重印')
    await user.click(dialog.getByRole('checkbox'))
    await user.click(dialog.getByRole('button', { name: '标记为重复图' }))
    await user.click(panel.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0]).toMatchObject({ version: 1, bundle_hash: BUNDLE, content_hash: CONTENT })
    expect(patches[0].figures).toEqual([
      ...originals, { ...figures[4], duplicate_of: 'artifact-2', duplicate_reason: '题干原图重印' },
      { artifact_id: 'artifact-6', path: figurePath('candidate-1', 6), role: 'solution',
        duplicate_of: 'artifact-1', duplicate_reason: '解析重复印刷，不含新增标注' },
    ])
    await user.click(panel.getByRole('button', { name: '编辑题目' }))
    await user.type(panel.getByRole('textbox', { name: '备注' }), '，已查原卷')
    await user.click(panel.getByText('已排除的重复内容'))
    await user.click(await panel.findByRole('button', { name: '恢复题图 6' }))
    await user.selectOptions(panel.getByRole('combobox', { name: '题图 6 归属' }), 'stem')
    await user.click(panel.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(patches).toHaveLength(2))
    expect(patches[1]).toMatchObject({ version: 2, bundle_hash: BUNDLE, content_hash: NEXT, notes_text: '已有人工备注，已查原卷' })
    expect((patches[1].figures as unknown[]).slice(0, 5)).toEqual((patches[0].figures as unknown[]).slice(0, 5))
    expect((patches[1].figures as unknown[])[5]).toEqual({
      artifact_id: 'artifact-6', path: figurePath('candidate-1', 6), role: 'stem',
      duplicate_of: null, duplicate_reason: null,
    })
    expect(approvals).toHaveLength(0)
  })

  it('纯图空文本四选项进入草稿并保留 A–D 标签，未关联图仍按题图 N 显示并阻止误批准', async () => {
    render(<ReviewWorkbench />)

    const options = within(await screen.findByLabelText('选项预览')).getAllByRole('listitem')
    expect(options).toHaveLength(4)
    expect(options.map((item) => item.textContent?.slice(0, 1))).toEqual(['A', 'B', 'C', 'D'])
    for (const item of options) {
      expect(item).not.toHaveTextContent('空选项')
      expect(item).toHaveTextContent('纯图选项尚未关联配图')
    }

    // 四张 stem 图未关联选项：按普通题干图显示题图 1–4，不标 A–D。
    expect(await screen.findByRole('img', { name: '题图 1' })).toBeInTheDocument()
    expect(screen.getByRole('img', { name: '题图 4' })).toBeInTheDocument()
    expect(screen.queryByAltText(/选项 [A-D] 配图/)).not.toBeInTheDocument()

    // 纯图选项未关联：显示待核对并阻止误批准。
    expect(screen.getByText(/还没有关联配图/)).toBeVisible()
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
    expect(patches).toHaveLength(0)
  })

  it('显式乱序绑定后保存结构化选项、配图关联与两份材料摘要，再按新版本批准', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await screen.findByLabelText('候选题编辑')

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    // 反向绑定：第一张图给 D、第四张给 A，证明按显式标签而不是位置或数量猜。
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 1 选项关联' }), 'D')
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 4 选项关联' }), 'A')
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 2 选项关联' }), 'B')
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 3 选项关联' }), 'C')
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0]).toMatchObject({
      version: 1,
      question_type: 'choice',
      bundle_hash: BUNDLE,
      content_hash: CONTENT,
      // 空文本纯图选项不被删除，标签原样保留。
      options_json: { options: Q2_OPTION_ENTRIES },
    })
    expect(patches[0].figures).toEqual([
      { artifact_id: 'artifact-1', path: figurePath('candidate-1', 1), role: 'stem', option_label: 'D' },
      { artifact_id: 'artifact-2', path: figurePath('candidate-1', 2), role: 'stem', option_label: 'B' },
      { artifact_id: 'artifact-3', path: figurePath('candidate-1', 3), role: 'stem', option_label: 'C' },
      { artifact_id: 'artifact-4', path: figurePath('candidate-1', 4), role: 'stem', option_label: 'A' },
    ])

    // 保存后按响应刷新的版本与摘要批准，不绕过原门禁。
    const approve = screen.getByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    await user.click(approve)

    await waitFor(() => expect(approvals).toHaveLength(1))
    expect(approvals[0]).toMatchObject({ version: 2, bundle_hash: BUNDLE, content_hash: NEXT })

    // 选项图显示在对应选项里，不再重复出现在题干网格。
    expect(await screen.findByAltText('选项 A 配图')).toBeInTheDocument()
    expect(screen.getByAltText('选项 D 配图')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '题干配图' })).not.toBeInTheDocument()
    expect(screen.queryByRole('img', { name: '题图 1' })).not.toBeInTheDocument()
  })

  it('删除选项时安全解除其配图关联，被解绑的图保留在题干图里', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await screen.findByLabelText('候选题编辑')

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 1 选项关联' }), 'A')
    await user.click(screen.getByRole('button', { name: '删除选项 A' }))

    // 剩余三个选项；第一张图回到未关联。
    expect(within(screen.getByLabelText('选项预览')).getAllByRole('listitem')).toHaveLength(3)
    expect(screen.getByRole('combobox', { name: '题图 1 选项关联' })).toHaveValue('')

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0].figures).toEqual([
      { artifact_id: 'artifact-1', path: figurePath('candidate-1', 1), role: 'stem', option_label: null },
      { artifact_id: 'artifact-2', path: figurePath('candidate-1', 2), role: 'stem' },
      { artifact_id: 'artifact-3', path: figurePath('candidate-1', 3), role: 'stem' },
      { artifact_id: 'artifact-4', path: figurePath('candidate-1', 4), role: 'stem' },
    ])
    // 保存不删空选项，剩余 B/C/D 仍保留且不变成题型未知。
    expect(patches[0].options_json).toEqual({ options: [
      { label: 'B', text: '' }, { label: 'C', text: '' }, { label: 'D', text: '' },
    ] })
    expect(patches[0].question_type).toBe('choice')
  })

  it('改图角色为解析图时清空选项关联', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await screen.findByLabelText('候选题编辑')

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 2 选项关联' }), 'B')
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 2 归属' }), 'solution')
    // 角色不再是题干图：关联被清空，也不提供关联选择。
    expect(screen.queryByRole('combobox', { name: '题图 2 选项关联' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0].figures).toEqual([
      { artifact_id: 'artifact-1', path: figurePath('candidate-1', 1), role: 'stem' },
      { artifact_id: 'artifact-2', path: figurePath('candidate-1', 2), role: 'solution', option_label: null },
      { artifact_id: 'artifact-3', path: figurePath('candidate-1', 3), role: 'stem' },
      { artifact_id: 'artifact-4', path: figurePath('candidate-1', 4), role: 'stem' },
    ])
  })

  it('非连续标签、多图与图文混合选项按显式标签关联后放行', async () => {
    const entries = [{ label: 'A', text: '文字选项' }, { label: 'C', text: '' }]
    savedCandidate = candidate({
      options_json: { options: entries },
      figures: stemFigures('candidate-1', 3),
    })
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext(savedCandidate, {
        markdown: '', stem_text: '如图。', options: [], option_entries: entries, question_type: 'choice',
      }))),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    const options = within(await screen.findByLabelText('选项预览')).getAllByRole('listitem')
    expect(options).toHaveLength(2)
    expect(options[0]).toHaveTextContent('A')
    expect(options[0]).toHaveTextContent('文字选项')
    expect(options[1]).toHaveTextContent('C')
    // 非连续标签不按位置补成 A/B。
    expect(within(screen.getByLabelText('选项预览')).queryByText('B')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    // 图文混合：文字选项 A 也可带图；纯图选项 C 关联两张图。
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 1 选项关联' }), 'A')
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 2 选项关联' }), 'C')
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 3 选项关联' }), 'C')
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0].options_json).toEqual({ options: entries })
    expect(patches[0].figures).toEqual([
      { artifact_id: 'artifact-1', path: figurePath('candidate-1', 1), role: 'stem', option_label: 'A' },
      { artifact_id: 'artifact-2', path: figurePath('candidate-1', 2), role: 'stem', option_label: 'C' },
      { artifact_id: 'artifact-3', path: figurePath('candidate-1', 3), role: 'stem', option_label: 'C' },
    ])

    // 关联齐全后不再阻塞批准。
    const approve = screen.getByRole('button', { name: '通过并保存' })
    await waitFor(() => expect(approve).toBeEnabled())
    // 一个选项展示多张受控配图。
    expect((await screen.findAllByAltText('选项 C 配图')).length).toBe(2)
    expect(screen.getByAltText('选项 A 配图')).toBeInTheDocument()
  })

  it('旧字符串数组候选保持兼容：草稿按位显示并沿用字符串数组保存', async () => {
    savedCandidate = candidate({ options_json: ['1', '2'], figures: stemFigures('candidate-1', 1) })
    server.use(
      http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(reviewContext(savedCandidate, {
        markdown: '', stem_text: '已知集合 A…', options: ['1', '2'], question_type: 'choice',
      }))),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    const options = within(await screen.findByLabelText('选项预览')).getAllByRole('listitem')
    expect(options).toHaveLength(2)
    expect(options[0]).toHaveTextContent('1')

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    expect(screen.getByLabelText('选项 A')).toHaveTextContent('1')
    // 旧形态没有标签：关联选择不出现，不猜。
    expect(screen.queryByRole('combobox', { name: '题图 1 选项关联' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0].options_json).toEqual(['1', '2'])
    expect(patches[0]).toMatchObject({ bundle_hash: BUNDLE, content_hash: CONTENT })
  })

  it('切换候选后草稿不残留上一题的选项标签', async () => {
    const second = candidate({ id: 'candidate-2', options_json: ['x', 'y'], figures: [] })
    server.use(
      http.get(`${BASE}/reviews`, () => HttpResponse.json({
        items: [reviewItem(), { ...reviewItem('candidate-2'), stem_text: '第二道候选题', question_no: '3' }],
        total: 2, page: 1, page_size: 20,
      })),
      http.get(`${BASE}/question-candidates/candidate-2/review-context`, () => HttpResponse.json(reviewContext(second, {
        markdown: '', stem_text: '第二道候选题', options: ['x', 'y'], question_type: 'choice',
      }))),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await screen.findByLabelText('候选题编辑')

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 1 选项关联' }), 'A')

    // 有未保存修改：放弃后切到第二题。
    await user.click(screen.getByRole('button', { name: '选择题目 · 批量处理' }))
    await user.click(screen.getByRole('button', { name: '放弃修改' }))
    await user.click(await screen.findByRole('button', { name: /第二道候选题/ }))

    const options = within(await screen.findByLabelText('选项预览')).getAllByRole('listitem')
    expect(options).toHaveLength(2)
    expect(options[0]).toHaveTextContent('x')
    // 上一题的标签与关联选择不残留。
    expect(screen.queryByAltText(/选项 [A-D] 配图/)).not.toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: /选项关联/ })).not.toBeInTheDocument()
  })

  it('保存失败时显示错误且不批准，纯图选项不被删除', async () => {
    server.use(
      http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
        patches.push(await request.json() as Record<string, unknown>)
        return HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'save failed' } }, { status: 500 })
      }),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await screen.findByLabelText('候选题编辑')

    await user.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(patches).toHaveLength(1))
    // 失败不伪成功：错误可见，选项仍在，批准被阻止且未发出。
    expect(await screen.findByText('操作失败，请稍后重试。')).toBeVisible()
    expect(within(screen.getByLabelText('选项预览')).getAllByRole('listitem')).toHaveLength(4)
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
    expect(approvals).toHaveLength(0)
  })

  it('缺资产的题图保留占位并禁用关联，不伪造成成功', async () => {
    server.use(http.get(`${BASE}/imports/${JOB}/question-source-bundles/q0002/figures/f2`, () =>
      new HttpResponse(null, { status: 404 }),
    ))
    savedCandidate = candidate({
      figures: [
        ...stemFigures('candidate-1', 1),
        { artifact_id: null, path: `/api/v1/imports/${JOB}/question-source-bundles/q0002/figures/f2`, role: 'stem' },
      ],
    })
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    expect(await screen.findByText(MISSING_ASSET)).toBeVisible()
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    // 没有 artifact_id 的条目不能被关联成选项身份。
    expect(screen.getByRole('combobox', { name: '题图 2 选项关联' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
  })
  it('清除纯图选项标签不会删除该项，保持四项并阻塞批准', async () => {
    server.use(http.patch(`${BASE}/question-candidates/:id`, async ({ request }) => {
      patches.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json({ error: { code: 'VALIDATION_ERROR', message: '选项缺少唯一标签' } }, { status: 400 })
    }))
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await screen.findByLabelText('候选题编辑')
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.selectOptions(screen.getByRole('combobox', { name: '选项 A 标签' }), '')
    expect(within(screen.getByLabelText('选项预览')).getAllByRole('listitem')).toHaveLength(4)
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(patches).toHaveLength(1))
    expect((patches[0].options_json as { options: unknown[] }).options).toHaveLength(4)
    expect((patches[0].options_json as { options: unknown[] }).options[0]).toEqual({ label: null, text: '' })
    expect(await screen.findByText('提交的内容不符合要求，请按提示修正后重试。')).toBeVisible()
    expect(within(screen.getByLabelText('选项预览')).getAllByRole('listitem')).toHaveLength(4)
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeDisabled()
    expect(approvals).toHaveLength(0)
  })
})
