// 模块职责：前端自动化测试（frontend/tests/unit/candidate-editor-figures.test.tsx）。

import { screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { CandidateEditor, type CandidateDraft } from '@/features/reviews/CandidateEditor'
import type { ReviewContextDto } from '@/lib/api'
import { installFailedImageDecode, restoreImageDecode } from '../helpers/image-decode'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BUNDLE = 'a'.repeat(64)
const CONTENT = 'b'.repeat(64)
const FIGURE_PATH = '/api/v1/question-candidates/candidate-1/figures/artifact-1'
const MISSING_ASSET = '这条题图没有 artifact_id，缺少可核对的资产：请在来源 PDF 中查看题图'

const draft: CandidateDraft = {
  questionType: 'choice',
  stem: '已知集合 A…',
  options: [{ label: null, text: '1' }, { label: null, text: '2' }],
  answer: 'A',
  solution: '解析正文',
  figures: [],
}

function context(figures: unknown, candidateId = 'candidate-1', problems: string[] = [], evidence?: Record<string, unknown>): ReviewContextDto {
  return {
    candidate: {
      id: candidateId,
      status: 'review_required',
      question_type: 'choice',
      stem_text: '已知集合 A…',
      options_json: ['1', '2'],
      answer_text: 'A',
      solution_text: '解析正文',
      formulas: null,
      figures: figures as ReviewContextDto['candidate']['figures'],
      content_fingerprint: 'd'.repeat(64),
      embedding_status: 'ready',
      version: 1,
      hard_gate_failed: true,
      duplicate_of_question_id: null,
      question_no: '12',
      page_range: { start: 1, end: 1 },
      markdown_span: { start: 0, end: 20 },
      block_ids: ['block-1'],
      split_evidence: evidence ?? { problems },
      duplicate_evidence: null,
      bundle_hash: BUNDLE,
      content_hash: CONTENT,
    },
    paper: { id: 'paper-1', paper_title: '2026年徐汇期末', standard_file_id: null, source_url: null },
    formal_question: null,
    source: { page_range: { start: 1, end: 1 }, markdown_span: { start: 0, end: 20 }, block_ids: ['block-1'] },
    relation_id: null,
  }
}

function editor(figures: unknown, candidateId = 'candidate-1', onDraftChange: (draft: CandidateDraft) => void = () => {}, problems: string[] = [], stem = draft.stem, evidence?: Record<string, unknown>) {
  return (
    <CandidateEditor
      context={context(figures, candidateId, problems, evidence)}
      draft={{ ...draft, stem, figures: figures as CandidateDraft['figures'] }}
      repaired={false}
      busy={false}
      submissionDisabled={false}
      error={null}
      onDraftChange={onDraftChange}
      onSave={() => {}}
      onApprove={() => {}}
      onDuplicate={() => {}}
      onReject={() => {}}
      onNext={() => {}}
    />
  )
}

describe('候选编辑区题图', () => {
  const calls: string[] = []
  const revoked: string[] = []

  beforeEach(() => {
    calls.length = 0
    revoked.length = 0
    if (typeof URL.createObjectURL !== 'function') URL.createObjectURL = () => ''
    if (typeof URL.revokeObjectURL !== 'function') URL.revokeObjectURL = () => {}
    let serial = 0
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:candidate-figure-${serial++}`)
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation((url) => {
      revoked.push(String(url))
    })
    server.use(
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, ({ request }) => {
        calls.push(request.url)
        return new HttpResponse(new Blob(['figure'], { type: 'image/png' }))
      }),
    )
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('在题目预览显示配图校验失败原因，不只留下题干占位', () => {
    render(editor([], 'candidate-2', () => {}, [], '（题干未识别）', {
      problems: ['missing_stem', 'recognition_failed'],
      reuse: { status: 'reparse_failed', reason: '题目配图归属无效', code: 'QUESTION_EXTRACT_INVALID' },
    }))
    expect(screen.getByRole('alert')).toHaveTextContent('上次识别未完成')
    expect(screen.getByRole('alert')).toHaveTextContent('题目配图归属无效')
    expect(screen.getByRole('alert')).toHaveTextContent('不会自动重试')
  })

  it('切换正常候选后不残留上一题识别失败提示', () => {
    const view = render(editor([], 'candidate-2', () => {}, [], '（题干未识别）', {
      reuse: { status: 'reparse_failed', reason: '题目配图归属无效' },
    }))
    expect(screen.getByRole('alert')).toHaveTextContent('题目配图归属无效')
    view.rerender(editor([], 'candidate-3'))
    expect(screen.queryByText('题目配图归属无效')).not.toBeInTheDocument()
    expect(screen.queryByText('上次识别未完成')).not.toBeInTheDocument()
  })

  it('裁框失败显示具体原因并提示退回裁剪', () => {
    render(editor([], 'candidate-2', () => {}, [], '（题干未识别）', {
      reuse: { status: 'needs_recrop', reason: '来源裁框不完整' },
    }))
    expect(screen.getByRole('alert')).toHaveTextContent('来源裁框不完整')
    expect(screen.getByRole('alert')).toHaveTextContent('退回裁剪修改')
  })

  it.each([null, '', '   ', 123])('失败原因缺失或格式无效时显示安全提示（%s）', (reason) => {
    render(editor([], 'candidate-2', () => {}, [], '（题干未识别）', {
      reuse: { status: 'reparse_failed', reason },
    }))
    expect(screen.getByRole('alert')).toHaveTextContent('未保存具体失败原因，请对照来源材料核对。')
  })

  it.each(['whole_reused', 'reparse_completed', 'vision_reparse_completed', 'unknown'])('非失败状态不展示旧错误原因（%s）', (status) => {
    render(editor([], 'candidate-3', () => {}, [], draft.stem, {
      reuse: { status, reason: '题目配图归属无效' },
    }))
    expect(screen.queryByText('上次识别未完成')).not.toBeInTheDocument()
    expect(screen.queryByText('题目配图归属无效')).not.toBeInTheDocument()
  })

  it('失败原因作为纯文本显示，不执行 HTML', () => {
    const reason = '<img src="invalid" onerror="alert(1)">'
    render(editor([], 'candidate-2', () => {}, [], '（题干未识别）', {
      reuse: { status: 'reparse_failed', reason },
    }))
    expect(screen.getByRole('alert')).toHaveTextContent(reason)
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
  })

  it('向人工审核员说明解析版缺失的字段和来源引用', () => {
    render(editor([], 'candidate-1', () => {}, [
      'answer_expected_missing', 'solution_expected_missing',
      'answer_source_ref_missing', 'solution_source_ref_missing',
    ]))
    expect(screen.getByText('原卷有答案片段，但答案未识别，请对照来源核对。')).toBeInTheDocument()
    expect(screen.getByText('原卷有解析片段，但解析未识别，请对照来源核对。')).toBeInTheDocument()
    expect(screen.getByText('答案缺少来源片段引用，请对照来源核对。')).toBeInTheDocument()
    expect(screen.getByText('解析缺少来源片段引用，请对照来源核对。')).toBeInTheDocument()
  })

  it('有 artifact_id 的题图按认证接口读 blob，不拿候选里的 path 当 img src', async () => {
    render(editor([{ artifact_id: 'artifact-1', path: FIGURE_PATH }]))

    const image = await screen.findByRole('img', { name: '题图 1' })
    expect(image).toHaveAttribute('src', 'blob:candidate-figure-0')
    expect(calls.some((url) => url.endsWith('/question-candidates/candidate-1/figures/artifact-1'))).toBe(true)
    expect(screen.queryByText(/缺少可核对的资产/)).not.toBeInTheDocument()
    // 审核预览栏比题库详情页窄：题图按更小的上限显示，不占满整屏。
    expect(image).toHaveClass('max-h-56')
  })

  it('没有 artifact_id 的题图保持占位并说明缺少可核对资产', async () => {
    render(editor([
      { artifact_id: 'artifact-1', path: FIGURE_PATH },
      { artifact_id: null, path: '/api/v1/imports/job-1/question-source-bundles/q0001/figures/f1' },
    ]))

    expect(await screen.findByRole('img', { name: '题图 1' })).toBeInTheDocument()
    expect(screen.getByText(MISSING_ASSET)).toBeVisible()
    expect(screen.getByLabelText('缺少可核对资产的题图')).toBeVisible()
    expect(screen.getAllByText('题图 2').length).toBeGreaterThan(0)
    expect(screen.queryByText('/api/v1/imports/job-1/question-source-bundles/q0001/figures/f1')).toBeNull()
    // 缺资产的那条不能拿 path 去请求，只能保留占位说明。
    expect(calls.length).toBe(1)
  })

  it('题图加载失败时显示错误，不把占位当成成功', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, () => (
        HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: 'missing' } }, { status: 404 })
      )),
    )
    render(editor([{ artifact_id: 'artifact-1', path: FIGURE_PATH }]))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('题图 1 没有加载成图像：这张题图的资产不存在或已被删除。')
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    expect(screen.queryByText(/请在来源 PDF 中查看题图/)).not.toBeInTheDocument()
  })

  it('题图解码失败时显示错误，重新加载后恢复', async () => {
    const user = userEvent.setup()
    installFailedImageDecode()
    try {
      render(editor([{ artifact_id: 'artifact-1', path: FIGURE_PATH }]))

      const alert = await screen.findByRole('alert')
      expect(alert).toHaveTextContent('题图 1 没有加载成图像：题图没有解码成图像。')
      expect(screen.queryByRole('img')).not.toBeInTheDocument()
      expect(screen.queryByText(/请在来源 PDF 中查看题图/)).not.toBeInTheDocument()
      // 解码失败的 blob URL 当场释放，不留给下一次渲染。
      expect(revoked).toContain('blob:candidate-figure-0')

      restoreImageDecode()
      await user.click(screen.getByRole('button', { name: '重试加载题图' }))
      expect(await screen.findByRole('img', { name: '题图 1' })).toBeInTheDocument()
      expect(screen.queryByText(/没有加载成图像/)).not.toBeInTheDocument()
    } finally {
      restoreImageDecode()
    }
  })

  it('切换候选题和卸载时释放对象 URL', async () => {
    const view = render(editor([{ artifact_id: 'artifact-1', path: FIGURE_PATH }]))
    expect(await screen.findByRole('img', { name: '题图 1' })).toBeInTheDocument()
    expect(revoked).toEqual([])

    view.rerender(editor([{ artifact_id: 'artifact-1', path: FIGURE_PATH }], 'candidate-2'))
    await waitFor(() => expect(revoked).toContain('blob:candidate-figure-0'))

    expect(await screen.findByRole('img', { name: '题图 1' })).toHaveAttribute('src', 'blob:candidate-figure-1')
    view.unmount()
    await waitFor(() => expect(revoked).toContain('blob:candidate-figure-1'))
  })

  it('疑似重印、已排除和非重复图分别显示；只对已核实的图对提供快捷对比和同步缩放', async () => {
    const user = userEvent.setup()
    const changed = vi.fn()
    const figures = [1, 2, 3, 4].map((n) => ({
      artifact_id: `artifact-${n}`, path: FIGURE_PATH.replace('artifact-1', `artifact-${n}`), role: n === 1 ? 'stem' : 'solution',
      ...(n === 4 ? { duplicate_of: 'artifact-1', duplicate_reason: '已确认重复', duplicate_origin: 'ai' } : {}),
    }))
    const evidence = {
      pipeline_version: 'mineru-region-v1',
      part_refs: [{ part_id: 's', page_no: 1 }, { part_id: 'a', page_no: 20 }],
      figure_refs: figures.map(({ artifact_id }, index) => ({
        artifact_id, figure_id: `f${index + 1}`, source_part_id: index === 0 ? 's' : 'a',
      })),
      reprint_review: [
        { kind: 'figure', status: 'duplicate', figure_id: 'f2', source_part_id: 'a', kept_figure_id: 'f1', kept_source_part_id: 's' },
        { kind: 'figure', status: 'distinct', figure_id: 'f3', source_part_id: 'a', has_additions: true },
        { kind: 'figure', status: 'uncertain', figure_id: 'f4', source_part_id: 'a' },
        { kind: 'text', status: 'duplicate', source_part_id: 's' },
        { kind: 'figure', status: 'uncertain', figure_id: 'f3', source_part_id: 's', has_additions: true },
      ],
    }
    render(editor(figures, 'candidate-1', changed, [], '如图', evidence))
    const pending = within(screen.getByRole('region', { name: '待核对的配图' }))
    expect(screen.getByLabelText('解析配图数')).toHaveTextContent('配图 2 张')
    expect(pending.getByText('题图 2 · 第 20 页 ↔ 题图 1 · 第 1 页')).toBeVisible()
    expect(pending.queryByText(/题图 3|题图 4/)).not.toBeInTheDocument()
    expect(pending.getByText(/可能含新增标注/)).toBeVisible()
    expect(pending.getAllByRole('listitem')).toHaveLength(2)
    await user.click(await pending.findByRole('button', { name: '核对题图 2与题图 1' }))
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByRole('combobox')).toHaveValue('artifact-1')
    expect(dialog.getByRole('button', { name: '标记为重复图' })).toBeDisabled()
    await user.click(dialog.getByRole('button', { name: '放大两图' }))
    for (const img of dialog.getAllByRole('img')) expect(img).toHaveStyle({ width: '150%' })
    await user.click(dialog.getByRole('button', { name: '适合窗口' }))
    for (const img of dialog.getAllByRole('img')) expect(img).toHaveStyle({ width: '100%' })
    await user.click(dialog.getByRole('button', { name: '关闭' }))
    expect(changed).not.toHaveBeenCalled()
    await user.click(screen.getByText('已排除的重复内容'))
    expect(screen.getByRole('img', { name: '对应保留的题图 1' })).toBeVisible()
    expect(screen.getByRole('img', { name: '已排除的题图 4' })).toBeVisible()
    expect(screen.getByText(/保留图 · 对应已排除的题图 4/)).toBeVisible()
  })

  it('只显示上游明确给出的交叉核对问题；解析引用题干图不自行触发缺图提示', () => {
    const view = render(editor([], 'candidate-1', undefined, [], '如图，参照题干图。'))
    expect(screen.queryByText(/遗漏独立配图/)).not.toBeInTheDocument()
    view.rerender(editor([], 'candidate-1', undefined, [
      'figure_reference_invalid', 'option_figure_invalid', 'answer_option_invalid', 'solution_figure_required',
    ]))
    for (const message of [/图文引用对应不上/, /选项与配图的对应关系有疑问/, /答案与选项标签不一致/, /若解析直接引用题干图，无需重复添加/]) {
      expect(screen.getByText(message)).toBeVisible()
    }
  })

  it('来源缺失或歧义、手动 PDF 和非 MinerU 审阅记录不得开启人工排除', async () => {
    const figures = [1, 2].map((n) => ({ artifact_id: `artifact-${n}`, path: FIGURE_PATH.replace('artifact-1', `artifact-${n}`), role: 'stem' }))
    const refs = figures.map(({ artifact_id }, index) => ({ artifact_id, figure_id: `f${index}`, source_part_id: 's' }))
    const source = { pipeline_version: 'mineru-region-v1', part_refs: [{ part_id: 's', page_no: 2 }], figure_refs: refs }
    const view = render(editor(figures))
    await screen.findByRole('img', { name: '题图 1' })
    expect(screen.queryByRole('button', { name: /对比原图|标记为重复图/ })).not.toBeInTheDocument()
    for (const evidence of [
      { ...source, source_type: 'pdf_manual' }, { ...source, recognition_review: {} },
      { ...source, figure_refs: refs.map((ref) => ({ ...ref, figure_id: 'f0' })) },
      { ...source, figure_refs: [...refs, refs[0]] }, { ...source, part_refs: [...source.part_refs, ...source.part_refs] },
    ]) {
      view.rerender(editor(figures, 'candidate-1', undefined, [], draft.stem, evidence))
      expect(screen.queryByRole('button', { name: /对比原图|标记为重复图/ })).not.toBeInTheDocument()
    }
  })

  it('正文直接引用的图可比对不可排除；未分类图能恢复归属，但不能作为保留图', async () => {
    const user = userEvent.setup()
    const figures = ['stem', 'solution', null].map((role, index) => ({
      role, artifact_id: `artifact-${index + 1}`, path: FIGURE_PATH.replace('artifact-1', `artifact-${index + 1}`),
    }))
    const evidence = {
      pipeline_version: 'mineru-region-v1', part_refs: [{ part_id: 's', page_no: 2 }],
      figure_refs: figures.map(({ artifact_id }, index) => ({ artifact_id, figure_id: `f${index}`, source_part_id: 's' })),
    }
    render(editor(figures, 'candidate-1', undefined, [], `![题干图](${FIGURE_PATH})`, evidence))
    await user.click(await screen.findByRole('button', { name: '题图 1 对比原图' }))
    let dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByText(/直接引用这张图/)).toBeVisible()
    expect(dialog.queryByRole('button', { name: '标记为重复图' })).not.toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: '关闭' }))
    await user.click(screen.getByRole('button', { name: '题图 2 对比原图' }))
    dialog = within(screen.getByRole('dialog'))
    await user.selectOptions(dialog.getByRole('combobox'), 'artifact-3')
    expect(dialog.getByText('请先确认保留图的归属。')).toBeVisible()
    expect(dialog.queryByRole('button', { name: '标记为重复图' })).not.toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: '关闭' }))
    await user.click(screen.getByRole('button', { name: '题图 2 标记为重复图' }))
    dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByRole('option', { name: /题图 1/ })).toBeInTheDocument()
    expect(dialog.queryByRole('option', { name: /题图 3/ })).not.toBeInTheDocument()
  })

  it('同一资产的不同引用独立分类，未分类不进入题干，归属修改进入保存草稿', async () => {
    const user = userEvent.setup()
    const changed = vi.fn()
    render(editor([
      { artifact_id: 'artifact-1', path: FIGURE_PATH, role: 'stem' },
      { artifact_id: 'artifact-1', path: FIGURE_PATH, role: 'solution' },
      { artifact_id: 'artifact-1', path: FIGURE_PATH },
    ], 'candidate-1', changed))
    await screen.findAllByRole('img', { name: /题图/ })
    expect(screen.getByRole('region', { name: '题干配图' })).toBeVisible()
    expect(screen.getByRole('region', { name: '未分类配图' })).toBeVisible()
    const summary = screen.getByText('答案与解析')
    const explanation = summary.closest('details')!
    expect(explanation).toHaveAttribute('open')
    expect(explanation).toContainElement(await screen.findByLabelText('解析配图'))
    expect(screen.getByLabelText('题干配图数')).toHaveTextContent('配图 1 张')
    expect(screen.getByLabelText('解析配图数')).toHaveTextContent('配图 1 张')
    expect(screen.getByText(/未分类配图 1 张/)).toBeVisible()
    await user.click(summary)
    expect(explanation).not.toHaveAttribute('open')
    await user.click(summary)
    expect(explanation).toHaveAttribute('open')
    const solutionFigures = within(explanation).getByRole('region', { name: '解析配图' })
    expect(solutionFigures).toBeVisible()
    expect(within(explanation).getByText('解析正文').compareDocumentPosition(solutionFigures) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(explanation).queryByRole('region', { name: '题干配图' })).not.toBeInTheDocument()
    expect(calls).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.selectOptions(screen.getByRole('combobox', { name: '题图 3 归属' }), 'solution')
    expect(changed).toHaveBeenCalledWith(expect.objectContaining({ figures: [
      expect.objectContaining({ role: 'stem' }),
      expect.objectContaining({ role: 'solution' }),
      expect.objectContaining({ role: 'solution' }),
    ] }))
  })
  it('候选没有题图时不显示题图区，也不发请求', async () => {
    render(editor([]))

    expect(screen.queryByLabelText('缺少可核对资产的题图')).not.toBeInTheDocument()
    expect(screen.queryByText('正在加载题图资产…')).not.toBeInTheDocument()
    expect(calls.length).toBe(0)
  })

  it.each(['3', '4', '17'])('第 %s 题 Markdown 图片使用受控资产而不是文字，正文配图不重复', async (number) => {
    const stem = `第 ${number} 题 $x_1^2$\n![几何配图](${FIGURE_PATH})`
    render(editor([{ artifact_id: 'artifact-1', path: FIGURE_PATH, role: 'stem' }], 'candidate-1', () => {}, [], stem))
    const image = await screen.findByRole('img', { name: '几何配图' })
    expect(image).toHaveAttribute('src', expect.stringMatching(/^blob:/))
    const preview = screen.getByLabelText('题干预览')
    expect(preview.querySelectorAll('.katex')).toHaveLength(1)
    expect(preview).not.toHaveTextContent('![几何配图]')
    expect(screen.getAllByRole('img')).toHaveLength(1)
    expect(calls.every((url) => url.includes('/question-candidates/candidate-1/figures/artifact-1'))).toBe(true)
  })

  it('不根据模型图片地址猜测资产或把解析图放入题干', async () => {
    render(editor([{ artifact_id: 'artifact-1', path: FIGURE_PATH, role: 'solution' }], 'candidate-1', () => {}, [], `![答案图片](${FIGURE_PATH})\n![外部图](https://untrusted.example/image.png)`))
    await screen.findByRole('region', { name: '解析配图' })
    expect(screen.getAllByText(/图片引用尚未匹配题干资产/)).toHaveLength(2)
    expect(screen.getByLabelText('题干预览').querySelector('img')).toBeNull()
    expect(calls.some((url) => url.includes('untrusted.example'))).toBe(false)
  })
})
