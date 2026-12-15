import { screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import type { ReactElement } from 'react'

// 历史详情/拒绝/全量分页用例显式切“全部”；产品默认仍验证为“待审”。
async function renderAll(ui: ReactElement) {
  const result = render(ui)
  const select = await screen.findByLabelText('题目状态')
  await waitFor(() => expect(select).toBeEnabled())
  await userEvent.setup().selectOptions(select, 'all')
  await waitFor(() => expect(select).toBeEnabled())
  return result
}
import { PaperReviewCenter, ReviewListProvider } from '@/features/reviews/PaperReviewCenter'
import type { ReviewContextDto } from '@/lib/api'
import type { PaperCandidateDto } from '@/lib/api/paper-reviews'
import { server } from '../msw/server'
import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'

const BASE = 'http://localhost:3000/api/v1'
const PAPER = 'paper-1'
const OPTIONS = [{ label: 'A', text: '正数' }, { label: 'B', text: '负数' }]
const FIGURE_REVIEW_PENDING = 'AI 初审通过，解析配图待人工复审'
const row = (index: number, patch: Partial<PaperCandidateDto> = {}): PaperCandidateDto => ({
  id: `candidate-${index}`, paper_id: PAPER, paper_title: '数学试卷', source_order: index, question_no: String(index),
  review_route: 'required', status: 'review_required', question_type: 'choice', stem_text: `题目 ${index}：$x^2$`,
  question_id: null, quality_status: null, question_version: null, version: 1,
  rejection_reason: null, regeneration_status: null, regeneration_error: null, regenerated_from_id: null, ...patch,
})
const rejected = (index: number, patch: Partial<PaperCandidateDto> = {}) => row(index, {
  review_route: 'rejected', status: 'rejected', rejection_reason: '请修正分母识别', ...patch,
})
function context(item: PaperCandidateDto): ReviewContextDto {
  return {
    candidate: { ...item, options_json: { options: OPTIONS }, answer_text: null, solution_text: null, formulas: null,
      figures: null, content_fingerprint: 'a'.repeat(64), embedding_status: null, hard_gate_failed: false, duplicate_of_question_id: null },
    paper: { id: item.paper_id, paper_title: item.paper_title, standard_file_id: null, source_url: null },
    formal_question: null, source: { page_range: null, markdown_span: null, block_ids: null }, relation_id: null,
  }
}
function serve(initial: PaperCandidateDto[], history: PaperCandidateDto[] = []) {
  const rows = structuredClone(initial)
  const writes: { action: string; body: unknown }[] = []
  const reads: string[] = []
  const contexts: string[] = []
  // 新语义下前端不应再调用卷级登记接口；任何调用都会被记录并导致断言失败。
  const paperWrites: unknown[] = []
  server.use(
    http.get(`${BASE}/reviews/papers/:paper/candidates`, ({ request }) => {
      const url = new URL(request.url)
      reads.push(url.search)
      const status = url.searchParams.get('status') || 'all'
      const page = Number(url.searchParams.get('page') || 1)
      const size = Number(url.searchParams.get('page_size') || 20)
      const items = status === 'history' ? history : rows.filter((item) => status === 'all' ||
        status === 'rejected' && item.status === 'rejected' || status === 'pending' && item.status === 'review_required' ||
        status === 'failed' && item.regeneration_status === 'failed' || status === 'approved' && item.status === 'approved')
      return HttpResponse.json({ items: items.slice((page - 1) * size, page * size), total: items.length, page, page_size: size })
    }),
    http.get(`${BASE}/reviews`, () => HttpResponse.json({ items: rows.filter((item) => item.status === 'review_required' || item.review_route === 'provisional'), total: rows.filter((item) => item.status === 'review_required' || item.review_route === 'provisional').length, page: 1, page_size: 20 })),
    http.get(`${BASE}/question-candidates/:id/review-context`, ({ params }) => {
      contexts.push(String(params.id))
      const item = [...rows, ...history].find((item) => item.id === params.id)
      return item ? HttpResponse.json(context(item)) : new HttpResponse(null, { status: 404 })
    }),
    http.post(`${BASE}/question-candidates/:id/approve`, ({ params }) => {
      writes.push({ action: 'approve', body: { id: params.id } })
      const item = rows.find((item) => item.id === params.id)!
      Object.assign(item, { status: 'approved', review_route: 'approved', version: item.version + 1 })
      return HttpResponse.json({ question: { id: `question-${item.id}`, version: 1 } })
    }),
    // 保留卷级登记端点的桩：新语义下不应有请求命中它。
    http.post(`${BASE}/reviews/papers/:paper/approve`, async ({ request }) => {
      paperWrites.push(await request.json())
      return HttpResponse.json({ approved: 0, regeneration_queued: 0, paper_registered: true })
    }),
    http.patch(`${BASE}/question-candidates/:id/rejection`, async ({ request, params }) => {
      const body = await request.json() as { version: number; reason: string }
      writes.push({ action: 'suggestion', body })
      const item = rows.find((item) => item.id === params.id)!
      Object.assign(item, { rejection_reason: body.reason, version: item.version + 1 })
      return HttpResponse.json(context(item).candidate)
    }),
    http.post(`${BASE}/question-candidates/:id/regenerate`, async ({ request, params }) => {
      writes.push({ action: 'regenerate', body: await request.json() })
      const item = rows.find((item) => item.id === params.id)!
      Object.assign(item, { regeneration_status: 'queued', version: item.version + 1 })
      return HttpResponse.json(context(item).candidate)
    }),
    http.post(`${BASE}/question-candidates/:id/reject`, async ({ request, params }) => {
      const body = await request.json() as { reason: string }
      writes.push({ action: 'reject', body })
      const item = rows.find((item) => item.id === params.id)!
      Object.assign(item, { status: 'rejected', review_route: 'rejected', rejection_reason: body.reason, version: item.version + 1 })
      return HttpResponse.json(context(item).candidate)
    }),
  )
  return { rows, writes, reads, contexts, paperWrites }
}

describe('按卷审核与拒绝题重生成', () => {
  it('进入试卷默认只请求待审核题，主动切换才查看全部', async () => {
    const state = serve([row(1), row(2, { status: 'approved', review_route: 'approved' }), rejected(3)])
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await screen.findByText(/当前筛选 1 题/)
    expect(screen.getByLabelText('题目状态')).toHaveValue('pending')
    expect(state.reads.every((read) => read.includes('status=pending'))).toBe(true)
    expect(within(screen.getByLabelText('本卷题目')).getAllByRole('listitem')).toHaveLength(1)
    await userEvent.setup().selectOptions(screen.getByLabelText('题目状态'), 'all')
    await screen.findByText(/当前筛选 3 题/)
  })

  it.each(['由余弦定理求解。', null])('已通过题的查看记录按序显示解析配图（解析文字 %s）', async (solutionText) => {
    const approved = row(7, { status: 'approved', review_route: 'approved' })
    const state = serve([approved])
    const figure = (artifact_id: string, role: 'stem' | 'solution') => ({
      artifact_id, role, path: `/api/v1/question-candidates/${approved.id}/figures/${artifact_id}`,
    })
    const first = figure('solution-a', 'solution')
    const second = figure('solution-b', 'solution')
    const reviewContext = context(approved)
    server.use(http.get(`${BASE}/question-candidates/${approved.id}/review-context`, () => HttpResponse.json({
      ...reviewContext,
      candidate: {
        ...reviewContext.candidate,
        solution_text: solutionText,
        figures: [figure('stem-a', 'stem'), first, second],
      },
    })))

    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await userEvent.setup().click(await screen.findByRole('button', { name: '查看题目' }))
    const record = within(screen.getByRole('region', { name: '候选题记录' }))
    const images = within(await record.findByRole('region', { name: '解析配图' })).getAllByRole('img')
    expect(images.map((image) => image.getAttribute('src'))).toEqual([first.path, second.path])
    if (solutionText) expect(record.getByText(solutionText)).toBeVisible()
    expect(state.writes).toHaveLength(0)
  })

  it('第 17 题的只读记录按 A–D 标签展示纯图选项', async () => {
    const item = row(17, { status: 'approved', review_route: 'approved' })
    const state = serve([item])
    const payload = context(item)
    const labels = ['A', 'B', 'C', 'D']
    const figurePath = (label: string) => `/api/v1/question-candidates/${item.id}/figures/option-${label}`
    payload.candidate.options_json = { options: labels.map((label) => ({ label, text: '' })) }
    // 资产顺序与选项顺序不同，按语义标签关联。
    payload.candidate.figures = ['C', 'A', 'D', 'B'].map((label) => ({
      artifact_id: `option-${label}`, path: figurePath(label), role: 'stem', option_label: label,
    }))
    payload.candidate.ai_review = { status: 'passed' }
    server.use(http.get(`${BASE}/question-candidates/${item.id}/review-context`, () => HttpResponse.json(payload)))

    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await userEvent.setup().click(await screen.findByRole('button', { name: '查看题目' }))
    const record = within(screen.getByRole('region', { name: '候选题记录' }))
    const entries = within(await record.findByRole('list', { name: '题目选项' })).getAllByRole('listitem')
    expect(entries).toHaveLength(4)
    for (const [index, label] of labels.entries()) {
      const option = within(entries[index])
      expect(option.getAllByRole('img')).toHaveLength(1)
      expect(option.getByRole('img', { name: `选项 ${label} 配图` })).toHaveAttribute('src', figurePath(label))
      expect(option.getByText(label)).toBeVisible()
    }
    expect(record.queryByText(/配图请在审核工作台核对|选项内容缺失/)).not.toBeInTheDocument()
    expect(record.getByRole('heading', { name: 'AI审核通过' })).toBeVisible()
    expect(record.queryByText(FIGURE_REVIEW_PENDING)).not.toBeInTheDocument()
    expect(state.writes).toHaveLength(0)
  })

  it.each([
    { number: 23, initialRect: [45, 180, 305, 470], approvedAiStatus: 'passed', approvedHeading: 'AI审核通过' },
    { number: 27, initialRect: [74, 395, 313, 745], approvedAiStatus: 'stale', approvedHeading: 'AI 历史审核' },
  ])('第 $number 题在 AI 通过后显示解析配图待复审，人工通过后移除提示', async ({ number, initialRect, approvedAiStatus, approvedHeading }) => {
    const item = row(number)
    const state = serve([item])
    server.use(http.get(`${BASE}/question-candidates/${item.id}/review-context`, () => {
      const current = state.rows[0]
      const done = current.status === 'approved'
      const payload = context(current)
      payload.candidate.ai_review = { status: done ? approvedAiStatus : 'passed' }
      if (number === 23) {
        payload.candidate.ai_review.result = {
          schema_version: 'question-ai-review-transcription-v3',
          content_checks: { source_completeness: 'complete', transcription: 'consistent', figure_correspondence: 'matched' },
          source_content: { answer: 'present', solution: 'present' },
          field_checks: { stem_text: 'ok', options_json: 'ok', answer_text: 'ok', solution_text: 'ok', figures: 'ok' },
          corrections: [], source_conflicts: [], issues: [],
        }
      }
      payload.candidate.split_evidence = {
        source_type: 'zjw_question',
        requires_human_review: true,
        solution_figure_detection: done && approvedAiStatus === 'stale'
          ? { status: 'reviewer_selected' }
          : { status: 'found', regions: [{ source_part_id: 'answer', rect: initialRect }] },
      }
      return HttpResponse.json(payload)
    }))
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '审核题目' }))
    const editor = within(await screen.findByRole('region', { name: '候选题编辑' }))
    const review = within(editor.getByRole('region', { name: 'AI审核' }))
    expect(review.getByRole('heading', { name: FIGURE_REVIEW_PENDING })).toBeVisible()
    expect(review.queryByRole('heading', { name: 'AI审核通过' })).not.toBeInTheDocument()
    await user.click(editor.getByRole('button', { name: '通过并保存' }))
    await user.click(await screen.findByRole('button', { name: '查看题目' }))
    const record = within(screen.getByRole('region', { name: '候选题记录' }))
    expect(await record.findByRole('heading', { name: approvedHeading })).toBeVisible()
    expect(record.queryByText(FIGURE_REVIEW_PENDING)).not.toBeInTheDocument()
    expect(state.writes.map((write) => write.action)).toEqual(['approve'])
  })

  it('第 27 题待复审但 AI 结论失效时保留实际状态', async () => {
    const item = row(27)
    serve([item])
    const payload = context(item)
    payload.candidate.ai_review = { status: 'stale' }
    payload.candidate.split_evidence = {
      source_type: 'zjw_question',
      requires_human_review: true,
      solution_figure_detection: { status: 'found' },
    }
    server.use(http.get(`${BASE}/question-candidates/${item.id}/review-context`, () => HttpResponse.json(payload)))
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await userEvent.setup().click(await screen.findByRole('button', { name: '审核题目' }))
    const editor = within(await screen.findByRole('region', { name: '候选题编辑' }))
    expect(await editor.findByRole('heading', { name: 'AI 历史审核' })).toBeVisible()
    expect(editor.queryByText(FIGURE_REVIEW_PENDING)).not.toBeInTheDocument()
  })

  it('试卷卡片在通过总数之外显示现有的人工复审通过数', async () => {
    const completed = {
      import_job_id: 'job-1', source_type: 'zjw', total_count: 28, pending_count: 0,
      approved_count: 28, rejected_count: 0, regenerating_count: 0,
      regeneration_failed_count: 0, regenerated_pending_count: 0, status: 'approved', updated_at: '',
    }
    server.use(http.get(`${BASE}/reviews/papers`, () => HttpResponse.json({
      items: [
        { ...completed, paper_id: 'paper-5', paper_title: '考前模拟卷04', manual_approved_count: 3 },
        { ...completed, paper_id: 'paper-auto', paper_title: '仅自动通过的试卷', manual_approved_count: 0 },
        { ...completed, paper_id: 'paper-old', paper_title: '旧版统计试卷' },
      ],
      total: 3, page: 1, page_size: 20,
    })))
    render(<PaperReviewCenter />)

    const mixed = within((await screen.findByRole('heading', { name: '考前模拟卷04' })).closest('article')!)
    expect(mixed.getByText('28/28 题（100%）')).toBeVisible()
    expect(mixed.getByText('已通过 28')).toBeVisible()
    expect(mixed.getByText('其中人工复审通过 3')).toBeVisible()
    for (const name of ['仅自动通过的试卷', '旧版统计试卷']) {
      const card = within(screen.getByRole('heading', { name }).closest('article')!)
      expect(card.getByText('已通过 28')).toBeVisible()
      expect(card.queryByText(/人工复审通过/)).not.toBeInTheDocument()
    }
  })

  it('卷内可筛选人工复审通过的题目，重开链接保留筛选', async () => {
    const all = Array.from({ length: 28 }, (_, index) => row(index + 1, {
      status: 'approved', review_route: 'approved',
    }))
    const manual = all.filter((item) => [23, 27, 28].includes(item.source_order))
    const state = serve(all)
    const requestedStatuses: string[] = []
    server.use(http.get(`${BASE}/reviews/papers/${PAPER}/candidates`, ({ request }) => {
      const params = new URL(request.url).searchParams
      const status = params.get('status')
      if (status) requestedStatuses.push(status)
      const page = Number(params.get('page') || 1)
      const pageSize = Number(params.get('page_size') || 20)
      const rows = status === 'manual_approved' ? manual : status === 'all' ? all : []
      return HttpResponse.json({
        items: rows.slice((page - 1) * pageSize, page * pageSize), total: rows.length,
        page, page_size: pageSize,
        paper: { paper_id: PAPER, paper_title: '考前模拟卷04', total_count: 28, pending_count: 0,
          approved_count: 28, manual_approved_count: 3, rejected_count: 0, regenerating_count: 0,
          regeneration_failed_count: 0 },
      })
    }))
    window.history.replaceState(null, '', `/reviews?paper=${PAPER}&filter=all`)

    const user = userEvent.setup()
    const view = render(<PaperReviewCenter initialPaperId={PAPER} />)
    await screen.findByText('当前筛选 28 题')
    const select = screen.getByLabelText('题目状态')
    expect(within(select).getByRole('option', { name: '人工复审通过（3）' })).toBeInTheDocument()
    expect(screen.getByText('第 17 题')).toBeVisible()
    await user.selectOptions(select, 'manual_approved')

    await screen.findByText('当前筛选 3 题')
    expect(requestedStatuses).toContain('manual_approved')
    expect(screen.getByText('已通过 28/28 题（100%）')).toBeVisible()
    expect(screen.queryByText('第 17 题')).not.toBeInTheDocument()
    const reviewedRows = within(screen.getByLabelText('本卷题目')).getAllByRole('listitem')
    expect(reviewedRows).toHaveLength(3)
    for (const [index, number] of [23, 27, 28].entries()) {
      expect(within(reviewedRows[index]).getByText(`第 ${number} 题`)).toBeVisible()
    }
    expect(new URLSearchParams(window.location.search).get('filter')).toBe('manual_approved')

    await user.click(within(reviewedRows[0]).getByRole('button', { name: '查看题目' }))
    expect(await screen.findByRole('heading', { name: '第 23 题 · 已通过' })).toBeVisible()
    expect(await screen.findByRole('list', { name: '题目选项' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '通过并保存' })).not.toBeInTheDocument()
    expect(state.writes).toHaveLength(0)
    view.unmount()

    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await screen.findByText('当前筛选 3 题')
    expect(screen.getByLabelText('题目状态')).toHaveValue('manual_approved')
  })

  it('审核中心按服务端试卷分页，拒绝和复审数可见，链接保留试卷身份', async () => {
    const requests: string[] = []
    server.use(http.get(`${BASE}/reviews/papers`, ({ request }) => {
      const url = new URL(request.url)
      requests.push(url.search)
      const page = Number(url.searchParams.get('page') || 1)
      return HttpResponse.json({ items: [{ paper_id: `paper-${page}`, paper_title: `数学卷 ${page}`, import_job_id: 'job-1', total_count: 20,
        source_type: page === 1 ? 'zjw' : 'local_upload', pending_count: 1, approved_count: 18, rejected_count: 1, regenerating_count: 0, regeneration_failed_count: 0, regenerated_pending_count: 1, status: 'approved_with_repairs', updated_at: '' }], total: 2, page, page_size: 1 })
    }))
    const user = userEvent.setup()
    render(<PaperReviewCenter />)
    expect(await screen.findByRole('link', { name: '进入审核：数学卷 1' })).toHaveAttribute('href', '/reviews?paper=paper-1')
    expect(screen.getByText('生成后待复审 1')).toBeVisible()
    expect(screen.getByText('来源：组卷网')).toBeVisible()
    expect(screen.getAllByRole('article')).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: '下一页' }))
    expect(await screen.findByRole('link', { name: '进入审核：数学卷 2' })).toBeVisible()
    expect(screen.getByText('来源：本地文件')).toBeVisible()
    expect(screen.queryByText('来源：组卷网')).not.toBeInTheDocument()
    expect(requests.some((url) => url.includes('page=2'))).toBe(true)
    await user.selectOptions(screen.getByLabelText('试卷状态'), 'all')
    await waitFor(() => expect(requests.at(-1)).toContain('status=all'))
    expect(requests.at(-1)).toContain('page=1')
  })

  it('审核中心说明自动登记与单题重生成，不再有整卷确认动作', async () => {
    const state = serve([row(1), rejected(2)])
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    expect(await screen.findByText(/全部题目审核通过后会自动登记到试卷库，无需再次确认/)).toBeVisible()
    expect(screen.getByRole('link', { name: '前往试卷库' })).toHaveAttribute('href', '/papers')
    expect(screen.queryByRole('button', { name: '通过试卷' })).toBeNull()
    expect(screen.queryByRole('button', { name: '本卷全部通过' })).toBeNull()
    expect(state.paperWrites).toHaveLength(0)
    expect(state.writes).toHaveLength(0)
  })

  it('逐题拒绝必须填写建议，拒绝后返回本卷且不立即生成', async () => {
    const state = serve([row(1)])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '审核题目' }))
    await user.click(await screen.findByRole('button', { name: '拒绝候选' }))
    expect(screen.getByRole('button', { name: '确认拒绝' })).toBeDisabled()
    await user.type(screen.getByLabelText('拒绝原因'), '修正符号')
    await user.click(screen.getByRole('button', { name: '确认拒绝' }))
    expect(await screen.findByText('修改建议：修正符号')).toBeVisible()
    // 拒绝只保存建议：不调用模型、不发起卷级登记。
    expect(state.writes.map((write) => write.action)).toEqual(['reject'])
    expect(state.paperWrites).toHaveLength(0)
  })

  it('试卷模式下通过一题后自动打开下一道待审题', async () => {
    const state = serve([row(1), row(2)])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click((await screen.findAllByRole('button', { name: '审核题目' }))[0])
    expect(await screen.findByLabelText('候选题编辑')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '通过并保存' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['approve']))
    // 不退回试卷概览，直接接着审下一道待审题。
    await waitFor(() => expect(state.contexts).toContain('candidate-2'))
    expect(await screen.findByLabelText('候选题编辑')).toBeVisible()
    expect(screen.getByText('本页第 1 / 1 题')).toBeVisible()
    expect(screen.queryByRole('button', { name: '通过试卷' })).toBeNull()
  })

  it('通过本卷最后一道待审题后回到概览，只给自动登记提示与试卷库链接', async () => {
    const state = serve([row(1)])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '审核题目' }))
    await user.click(await screen.findByRole('button', { name: '通过并保存' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['approve']))

    // 最后一题直接通过；不出现整卷核对弹窗，也不再需要任何卷级请求。
    expect(await screen.findByRole('link', { name: '前往试卷库' })).toHaveAttribute('href', '/papers')
    expect(await screen.findByText(/全部题目审核通过后会自动登记到试卷库，无需再次确认/)).toBeVisible()
    expect(screen.queryByLabelText('候选题编辑')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByRole('button', { name: '通过试卷' })).toBeNull()
    expect(screen.queryByRole('button', { name: /确认登记试卷库|确认通过并处理拒绝题/ })).toBeNull()
    expect(state.paperWrites).toHaveLength(0)
    expect(state.writes).toHaveLength(1)
    expect(state.reads.every((query) => !query.includes('page_size=100'))).toBe(true)
  })

  it('全部已通过时也不预加载整卷 101 题，只按当前页分页', async () => {
    const state = serve(Array.from({ length: 101 }, (_, index) => row(index + 1, { status: 'approved', review_route: 'approved' })))
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await screen.findByText(/全部题目审核通过后会自动登记到试卷库/)
    expect(screen.getByRole('link', { name: '前往试卷库' })).toHaveAttribute('href', '/papers')
    expect(state.reads.some((query) => query.includes('page_size=100'))).toBe(false)
    expect(state.reads.every((query) => !query.includes('page_size=100'))).toBe(true)
    expect(state.paperWrites).toHaveLength(0)
    expect(state.writes).toHaveLength(0)
    expect(state.contexts).toHaveLength(0)
    // 普通分页仍然有效：101 题按 20 条一页共 6 页，只读当前页。
    await waitFor(() => expect(screen.getByText(/当前筛选 101 题/)).toBeVisible())
    expect(screen.getByText(/当前筛选 101 题/)).toBeVisible()
  })

  it('普通分页翻页不推断整卷完成、不伪报已入库', async () => {
    const state = serve(Array.from({ length: 21 }, (_, index) => index === 20 ? rejected(index + 1) : row(index + 1)))
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await waitFor(() => expect(screen.getByText(/当前筛选 21 题/)).toBeVisible())
    expect(screen.getAllByRole('button', { name: '审核题目' }).length).toBeGreaterThan(0)
    expect(screen.queryByText(/在试卷库可见|试卷已登记/)).toBeNull()
    await user.click(screen.getByRole('button', { name: '下一页' }))
    expect(await screen.findByText('修改建议：请修正分母识别')).toBeVisible()
    expect(screen.queryByText(/在试卷库可见|试卷已登记/)).toBeNull()
    expect(state.reads.some((query) => query.includes('page=2'))).toBe(true)
    expect(state.paperWrites).toHaveLength(0)
  })

  it.each(['queued', 'running'] as const)('拒绝题处于 %s 时概览不伪报已登记，只提示待复审', async (regeneration_status) => {
    const state = serve([
      ...Array.from({ length: 20 }, (_, index) => row(index + 1, { status: 'approved', review_route: 'approved' })),
      rejected(21, { regeneration_status }),
    ])
    const label = regeneration_status === 'queued' ? '等待重生成' : '重生成中'
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    // 第一页全是通过的题：仍然不能据此声称整卷已入库。
    await waitFor(() => expect(screen.getByText(/当前筛选 21 题/)).toBeVisible())
    expect(screen.queryByText(/在试卷库可见|试卷已登记/)).toBeNull()
    expect(screen.queryByRole('button', { name: '通过试卷' })).toBeNull()
    expect(state.reads.every((query) => !query.includes('page_size=100'))).toBe(true)
    expect(state.paperWrites).toHaveLength(0)

    // 第 21 题在后页：翻页后仍不伪报已入库，只显示该题的真实状态标签。
    await user.click(screen.getByRole('button', { name: '下一页' }))
    // 「重生成中」同时是筛选下拉的选项文案，这里只要求题目行内出现过该状态。
    await waitFor(() => expect(screen.getAllByText(label).length).toBeGreaterThan(0))
    expect(screen.queryByText(/在试卷库可见|试卷已登记/)).toBeNull()
    expect(state.paperWrites).toHaveLength(0)
    expect(state.writes).toHaveLength(0)
  })

  it('空卷不给任何入库成功提示，也不提供卷级登记入口', async () => {
    const state = serve([])
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    expect(await screen.findByText('当前筛选下没有题目。可切换到全部当前题目或历史版本。')).toBeVisible()
    expect(screen.queryByRole('button', { name: '通过试卷' })).toBeNull()
    expect(screen.queryByText(/在试卷库可见|试卷已登记/)).toBeNull()
    expect(state.writes).toHaveLength(0)
    expect(state.paperWrites).toHaveLength(0)
  })

  it('duplicate 关联作为最后一个完成项时同样不需要卷级动作', async () => {
    const state = serve([row(1, { status: 'duplicate', review_route: 'approved' }), row(2, { status: 'approved', review_route: 'approved' })])
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    expect(await screen.findByText('已关联相似题')).toBeVisible()
    expect(screen.getByText(/全部题目审核通过后会自动登记到试卷库/)).toBeVisible()
    expect(screen.getByRole('link', { name: '前往试卷库' })).toHaveAttribute('href', '/papers')
    expect(screen.queryByRole('button', { name: '通过试卷' })).toBeNull()
    expect(state.paperWrites).toHaveLength(0)
    expect(state.writes).toHaveLength(0)
  })

  it('PDF 部分通过且拒绝题生成中时只显示进度，不声称已登记', async () => {
    const state = serve([row(1, { status: 'approved', review_route: 'approved' }), rejected(2, { regeneration_status: 'queued' })])
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    expect(await screen.findByText('等待重生成')).toBeVisible()
    expect(screen.getByText('修改建议：请修正分母识别')).toBeVisible()
    expect(screen.queryByText(/在试卷库可见|试卷已登记/)).toBeNull()
    expect(state.paperWrites).toHaveLength(0)
  })

  it('待复核的暂准题仍按单题进入工作台，不因整卷状态被跳过', async () => {
    const provisional = row(1, { status: 'approved', review_route: 'provisional', question_id: 'question-1' })
    const state = serve([provisional])
    // 暂准题带正式题（quality_status=provisional），工作台据此允许复核。
    const payload = context(provisional)
    payload.formal_question = { id: 'question-1', version: 1, quality_status: 'provisional' } as ReviewContextDto['formal_question']
    server.use(http.get(`${BASE}/question-candidates/${provisional.id}/review-context`, () => HttpResponse.json(payload)))
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    expect(await screen.findByText('建议复核')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '审核题目' }))
    expect(await screen.findByLabelText('候选题编辑')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '通过并保存' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['approve']))
    expect(state.paperWrites).toHaveLength(0)
  })

  it('仍有生成中题目时通过待审题不声称已登记', async () => {
    const state = serve([row(1), rejected(2, { regeneration_status: 'running' })])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click((await screen.findAllByRole('button', { name: '审核题目' }))[0])
    await user.click(await screen.findByRole('button', { name: '通过并保存' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['approve']))
    expect(await screen.findByText('重生成中', { selector: 'span' })).toBeVisible()
    expect(screen.queryByText(/在试卷库可见|试卷已登记/)).toBeNull()
    expect(state.paperWrites).toHaveLength(0)
  })

  it('拒绝一题后也自动打开下一道待审题', async () => {
    const state = serve([row(1), row(2)])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click((await screen.findAllByRole('button', { name: '审核题目' }))[0])
    await user.click(await screen.findByRole('button', { name: '拒绝候选' }))
    await user.type(screen.getByLabelText('拒绝原因'), '修正分母识别')
    await user.click(screen.getByRole('button', { name: '确认拒绝' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['reject']))
    await waitFor(() => expect(state.contexts).toContain('candidate-2'))
    expect(await screen.findByLabelText('候选题编辑')).toBeVisible()
    expect(screen.queryByRole('button', { name: '通过试卷' })).toBeNull()
  })

  it('补充建议仅保存，刷新后保留；旧候选没有批准按钮', async () => {
    const state = serve([rejected(2, { rejection_reason: null })])
    const user = userEvent.setup()
    const view = await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    await waitFor(() => expect(screen.getByLabelText('修改建议')).toBeEnabled())
    expect(screen.getByRole('button', { name: '保存修改建议' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: '通过并保存' })).toBeNull()
    await user.type(screen.getByLabelText('修改建议'), '请保留根号范围')
    await user.click(screen.getByRole('button', { name: '保存修改建议' }))
    expect(await screen.findByText('修改建议：请保留根号范围')).toBeVisible()
    expect(state.writes.map((write) => write.action)).toEqual(['suggestion'])
    view.unmount()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    expect(await screen.findByText('修改建议：请保留根号范围')).toBeVisible()
  })

  describe.each([false, true])('选项展示（历史记录：%s）', (history) => {
    it.each([
      ['PDF/ZJW 对象容器', { options: OPTIONS }],
      ['对象数组', OPTIONS],
      ['旧版字符串数组', ['A. 正数', 'B. 负数']],
    ])('%s 保留选项标签和文本，不开放旧题批准', async (_name, options) => {
      const item = rejected(2, { regeneration_status: history ? 'completed' : null })
      const state = serve(history ? [row(10)] : [item], history ? [item] : [])
      const payload = context(item)
      payload.candidate.options_json = options
      server.use(http.get(`${BASE}/question-candidates/${item.id}/review-context`, () => HttpResponse.json(payload)))
      const user = userEvent.setup()
      await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
      if (history) {
        await waitFor(() => expect(screen.getByLabelText('题目状态')).toBeEnabled())
        await user.selectOptions(screen.getByLabelText('题目状态'), 'history')
      }
      await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
      const list = await screen.findByRole('list', { name: '题目选项' })
      const renderedOptions = within(list).getAllByRole('listitem')
      expect(renderedOptions).toHaveLength(2)
      // 分栏选项与原文旧选项都应只显示一个语义标签。
      expect(renderedOptions.map((option) => option.textContent?.replace(/[.．\s]/g, ''))).toEqual(['A正数', 'B负数'])
      expect(screen.queryByRole('button', { name: '通过并保存' })).toBeNull()
      expect(screen.queryByRole('button', { name: '重试单题重生成' })).toBeNull()
      if (history) {
        expect(screen.getByLabelText('修改建议')).toHaveAttribute('readonly')
        expect(screen.queryByRole('button', { name: '保存修改建议' })).toBeNull()
      }
      expect(state.writes).toHaveLength(0)
    })
  })

  it('历史拒绝版本只读，不可修改建议或重复生成', async () => {
    serve([row(10, { regenerated_from_id: 'candidate-2' })], [rejected(2, { regeneration_status: 'completed' })])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await screen.findByText('重生成完成，待复审')
    await user.selectOptions(screen.getByLabelText('题目状态'), 'history')
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    await waitFor(() => expect(screen.getByLabelText('修改建议')).toHaveAttribute('readonly'))
    expect(screen.queryByRole('button', { name: '保存修改建议' })).toBeNull()
    expect(screen.queryByRole('button', { name: '重试单题重生成' })).toBeNull()
    expect(screen.queryByRole('button', { name: '按建议重新生成本题' })).toBeNull()
    expect(screen.queryByRole('button', { name: '通过并保存' })).toBeNull()
  })

  it('新生成题回到原工作台复审，不继承整卷通过', async () => {
    const state = serve([row(10, { regenerated_from_id: 'candidate-2' })])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '审核题目' }))
    expect(await screen.findByText(/这是按修改建议重新生成的候选题/)).toBeVisible()
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '本卷全部通过' })).toBeNull()
    expect(state.writes).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: '返回本卷' }))
    expect(await screen.findByText('重生成完成，待复审')).toBeVisible()
  })

  it('拒绝题首次按建议重生成需要显式确认，仅提交当前题', async () => {
    const state = serve([rejected(2)])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    const regenerate = await screen.findByRole('button', { name: '按建议重新生成本题' })
    await waitFor(() => expect(regenerate).toBeEnabled())
    // 首次修复也必须先确认，点击本身不发请求。
    await user.click(regenerate)
    expect(state.writes).toHaveLength(0)
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('按建议重新生成本题？')
    expect(dialog).toHaveTextContent('仅处理这道题')
    await user.click(within(dialog).getByRole('button', { name: '确认重新生成' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['regenerate']))
    expect(state.writes[0].body).toEqual({ version: 1, reason: '请修正分母识别' })
    // 只提交被确认的那一道题。
    expect(state.contexts).toEqual(['candidate-2'])
    expect(await screen.findByText('等待重生成')).toBeVisible()
    expect(state.paperWrites).toHaveLength(0)
  })

  it('已确认材料摘要的拒绝题重生成会带上 bundle_hash 与 content_hash', async () => {
    const bundleHash = 'b'.repeat(64)
    const contentHash = 'c'.repeat(64)
    const item = rejected(2)
    const state = serve([item])
    // 材料摘要只从审核上下文读取；列表项不带哈希字段。
    const payload = context(item)
    payload.candidate.bundle_hash = bundleHash
    payload.candidate.content_hash = contentHash
    server.use(http.get(`${BASE}/question-candidates/${item.id}/review-context`, () => HttpResponse.json(payload)))
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    const regenerate = await screen.findByRole('button', { name: '按建议重新生成本题' })
    await waitFor(() => expect(regenerate).toBeEnabled())
    await user.click(regenerate)
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '确认重新生成' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['regenerate']))
    expect(state.writes[0].body).toEqual({
      version: 1, reason: '请修正分母识别', bundle_hash: bundleHash, content_hash: contentHash,
    })
    expect(state.paperWrites).toHaveLength(0)
  })

  it('建议未保存（dirty）时禁止重生成，保存后可确认重生成', async () => {
    const state = serve([rejected(2)])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    const regenerate = await screen.findByRole('button', { name: '按建议重新生成本题' })
    await waitFor(() => expect(regenerate).toBeEnabled())

    await user.type(screen.getByLabelText('修改建议'), '，并补全根号范围')
    await waitFor(() => expect(screen.getByRole('button', { name: '按建议重新生成本题' })).toBeDisabled())
    expect(state.writes).toHaveLength(0)

    // 保存建议只写建议，不调用模型；保存后返回本卷并提示可显式重生成。
    await user.click(screen.getByRole('button', { name: '保存修改建议' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['suggestion']))
    expect(await screen.findByText(/修改建议已保存，尚未调用模型/)).toBeVisible()

    // 重新打开拒绝记录：保存后的建议可用于显式重生成。
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    const afterSave = await screen.findByRole('button', { name: '按建议重新生成本题' })
    await waitFor(() => expect(afterSave).toBeEnabled())
    await user.click(afterSave)
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '确认重新生成' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['suggestion', 'regenerate']))
    expect((state.writes[1].body as { reason: string }).reason).toBe('请修正分母识别，并补全根号范围')
  })

  it('失败后仍可显式重试单题，并提交当前版本和保存的建议', async () => {
    const state = serve([rejected(2, { regeneration_status: 'failed', regeneration_error: '模型超时' })])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '重试单题重生成' })).toBeEnabled())
    expect(screen.getByText('失败原因：模型超时')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '重试单题重生成' }))
    expect(state.writes).toHaveLength(0)
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('重试这道拒绝题？')
    await user.click(within(dialog).getByRole('button', { name: '确认重试' }))
    expect(await screen.findByText('等待重生成')).toBeVisible()
    expect(state.writes).toEqual([{ action: 'regenerate', body: { version: 1, reason: '请修正分母识别' } }])
    expect(state.paperWrites).toHaveLength(0)
  })

  it('已排队或重生成中的拒绝题冻结建议，不提供重复生成入口', async () => {
    const state = serve([rejected(2, { regeneration_status: 'queued' })])
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await screen.findByText('等待重生成')
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '查看拒绝记录' }))
    await waitFor(() => expect(screen.getByLabelText('修改建议')).toHaveAttribute('readonly'))
    expect(screen.queryByRole('button', { name: '按建议重新生成本题' })).toBeNull()
    expect(screen.queryByRole('button', { name: '保存修改建议' })).toBeNull()
    expect(screen.getByText(/本轮重生成已启动，建议已冻结/)).toBeVisible()
    expect(state.writes).toHaveLength(0)
  })

  it('缺少修改建议时不能重生成，不把拒绝当通过', async () => {
    const state = serve([row(1), rejected(2, { rejection_reason: ' ' })])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click((await screen.findAllByRole('button', { name: /查看拒绝记录/ }))[0])
    await waitFor(() => expect(screen.getByLabelText('修改建议')).toBeEnabled())
    expect(screen.getByRole('button', { name: '按建议重新生成本题' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '保存修改建议' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: '通过并保存' })).toBeNull()
    expect(state.writes).toHaveLength(0)
    expect(state.paperWrites).toHaveLength(0)
  })

  it('未保存建议返回时需确认，不静默丢失编辑', async () => {
    serve([rejected(2)])
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    await waitFor(() => expect(screen.getByLabelText('修改建议')).toBeEnabled())
    await user.type(screen.getByLabelText('修改建议'), '，保留原题号')
    await user.click(screen.getByRole('button', { name: '← 返回本卷' }))
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('放弃未保存的建议')
    await user.click(within(dialog).getByRole('button', { name: '返回' }))
    expect(screen.getByLabelText('修改建议')).toHaveValue('请修正分母识别，保留原题号')
  })
})

describe('按卷进入指定候选，不把未在第一页误判为已处理', () => {
  it('从21题卷第二页打开第21题，定位真实审核队列页而非第一题', async () => {
    const rows = Array.from({ length: 21 }, (_, index) => row(index + 1))
    const state = serve(rows)
    const queuePages: number[] = []
    server.use(http.get(`${BASE}/reviews`, ({ request }) => {
      const page = Number(new URL(request.url).searchParams.get('page') || 1)
      queuePages.push(page)
      // Queue creation order can differ from paper source order.
      const ordered = [rows[1], ...rows.slice(2, 20), rows[0], rows[20]]
      return HttpResponse.json({ items: ordered.slice((page - 1) * 20, page * 20), total: 21, page, page_size: 20 })
    }))
    const user = userEvent.setup()
    await renderAll(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '下一页' }))
    await user.click(await screen.findByRole('button', { name: '审核题目' }))
    await waitFor(() => expect(state.contexts).toContain('candidate-21'))
    expect(state.contexts).not.toContain('candidate-2')
    expect(queuePages).toContain(2)
    expect(screen.getByLabelText('候选题编辑')).toBeVisible()
  })

  it.each(['missing', 'wrong-paper', 'processed', 'wrong-id'] as const)('指定题目%s时不静默打开其他题目', async (scenario) => {
    const state = serve([row(1)])
    const requested = row(21)
    if (scenario !== 'missing') {
      server.use(http.get(`${BASE}/reviews`, () => HttpResponse.json({ items: [requested], total: 1, page: 1, page_size: 20 })))
      const payload = context(requested)
      if (scenario === 'wrong-paper') payload.paper.id = 'another-paper'
      if (scenario === 'processed') payload.candidate.status = 'approved'
      if (scenario === 'wrong-id') payload.candidate.id = 'another-candidate'
      server.use(http.get(`${BASE}/question-candidates/${requested.id}/review-context`, () => HttpResponse.json(payload)))
    }
    render(<ReviewWorkbench initialPaperId={PAPER} initialCandidateId={requested.id} onExit={() => {}} />)
    await screen.findByRole('alert')
    expect(screen.queryByLabelText('候选题编辑')).toBeNull()
    expect(state.contexts).not.toContain('candidate-1')
    expect(state.writes).toHaveLength(0)
    expect(state.paperWrites).toHaveLength(0)
  })
})

describe('试卷列表返回缓存与后台刷新', () => {
  it('从列表进入详情再返回列表时，立即展示上次列表并在后台响应后更新', async () => {
    serve([row(1)])
    const makePaper = (patch: Partial<{ paper_title: string; pending_count: number; approved_count: number }> = {}) => ({
      paper_id: PAPER,
      paper_title: '2026 高一数学期中卷',
      source_type: 'zjw',
      import_job_id: 'job-1',
      total_count: 5,
      pending_count: 3,
      approved_count: 2,
      manual_approved_count: 0,
      rejected_count: 0,
      regenerating_count: 0,
      regeneration_failed_count: 0,
      regenerated_pending_count: 0,
      status: 'pending' as const,
      updated_at: '2026-12-16T00:00:00Z',
      ...patch,
    })

    let requestCount = 0
    let resolveBackgroundRefresh!: () => void
    const backgroundRefreshGate = new Promise<void>((resolve) => {
      resolveBackgroundRefresh = resolve
    })

    server.use(
      http.get(`${BASE}/reviews/papers`, async () => {
        requestCount += 1
        if (requestCount === 1) {
          return HttpResponse.json({ items: [makePaper()], total: 1, page: 1, page_size: 20 })
        }
        await backgroundRefreshGate
        return HttpResponse.json({
          items: [makePaper({ pending_count: 2, approved_count: 3 })],
          total: 1,
          page: 1,
          page_size: 20,
        })
      }),
    )

    const { rerender } = render(<ReviewListProvider><PaperReviewCenter /></ReviewListProvider>)
    expect(await screen.findByRole('heading', { name: '2026 高一数学期中卷' })).toBeVisible()
    expect(screen.getByText('待审 3')).toBeVisible()
    expect(screen.getByText('已通过 2')).toBeVisible()

    // 进入详情页
    rerender(<ReviewListProvider><PaperReviewCenter key="detail" initialPaperId={PAPER} /></ReviewListProvider>)
    expect(await screen.findByRole('link', { name: '← 返回试卷列表' })).toBeVisible()

    // 返回列表页：应立即展示上次缓存的列表且不显示加载遮罩
    rerender(<ReviewListProvider><PaperReviewCenter /></ReviewListProvider>)
    expect(screen.getByRole('heading', { name: '2026 高一数学期中卷' })).toBeVisible()
    expect(screen.getByText('待审 3')).toBeVisible()
    expect(screen.queryByText('正在加载试卷…')).toBeNull()

    // 后台刷新响应到达后更新列表数据
    await waitFor(() => expect(requestCount).toBe(2))
    resolveBackgroundRefresh()
    expect(await screen.findByText('待审 2')).toBeVisible()
    expect(screen.getByText('已通过 3')).toBeVisible()
  })
})
