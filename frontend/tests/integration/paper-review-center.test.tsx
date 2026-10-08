import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { PaperReviewCenter } from '@/features/reviews/PaperReviewCenter'
import type { ReviewContextDto } from '@/lib/api'
import type { PaperApprovalDto, PaperApprovalResultDto, PaperCandidateDto } from '@/lib/api/paper-reviews'
import { server } from '../msw/server'
import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'

const BASE = 'http://localhost:3000/api/v1'
const PAPER = 'paper-1'
const OPTIONS = [{ label: 'A', text: '正数' }, { label: 'B', text: '负数' }]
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
    http.get(`${BASE}/reviews`, () => HttpResponse.json({ items: rows.filter((item) => item.status === 'review_required'), total: rows.filter((item) => item.status === 'review_required').length, page: 1, page_size: 20 })),
    http.get(`${BASE}/question-candidates/:id/review-context`, ({ params }) => {
      contexts.push(String(params.id))
      const item = [...rows, ...history].find((item) => item.id === params.id)
      return item ? HttpResponse.json(context(item)) : new HttpResponse(null, { status: 404 })
    }),
    http.post(`${BASE}/question-candidates/:id/approve`, ({ params }) => {
      writes.push({ action: 'approve', body: { id: params.id } })
      const item = rows.find((item) => item.id === params.id)!
      Object.assign(item, { status: 'approved', review_route: 'approved', version: item.version + 1 })
      return HttpResponse.json(context(item).candidate)
    }),
    http.post(`${BASE}/reviews/papers/:paper/approve`, async ({ request }) => {
      const body = await request.json() as PaperApprovalDto
      writes.push({ action: 'paper', body })
      for (const entry of body.items) Object.assign(rows.find((item) => item.id === entry.id)!, { status: 'approved', review_route: 'approved' })
      for (const entry of body.rejected_items) Object.assign(rows.find((item) => item.id === entry.id)!, { regeneration_status: 'queued' })
      return HttpResponse.json({
        approved: body.items.length, regeneration_queued: body.rejected_items.length,
        paper_registered: rows.length > 0 && rows.every((item) =>
          item.status === 'approved' && item.review_route !== 'provisional' || item.status === 'duplicate'),
      } satisfies PaperApprovalResultDto)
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
  return { rows, writes, reads, contexts }
}

async function confirmPaper(user: ReturnType<typeof userEvent.setup>) {
  await waitFor(() => expect(screen.getByRole('button', { name: '通过试卷' })).toBeEnabled())
  await user.click(await screen.findByRole('button', { name: '通过试卷' }))
  await user.click(await screen.findByRole('button', { name: '确认通过并处理拒绝题' }))
}

describe('按卷审核与拒绝题重生成', () => {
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

  it.each([null, 'failed'] as const)('拒绝题保留在卷内（重生成状态：%s）；只通过待审题和重生成可重试拒绝题', async (regeneration_status) => {
    const state = serve([row(1), rejected(2, { regeneration_status }), row(3, { status: 'approved', review_route: 'approved' })])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    expect(await screen.findByText('修改建议：请修正分母识别')).toBeVisible()
    expect(state.writes).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    expect(await screen.findByRole('dialog')).toHaveTextContent('将通过 1 道题')
    await screen.findByRole('button', { name: '确认通过并处理拒绝题' })
    expect(screen.getByRole('dialog')).toHaveTextContent('重生成 1 道拒绝题')
    await user.dblClick(screen.getByRole('button', { name: '确认通过并处理拒绝题' }))
    await waitFor(() => expect(state.writes).toHaveLength(1))
    expect(state.writes[0]).toEqual({ action: 'paper', body: { items: [{ id: 'candidate-1', version: 1 }], rejected_items: [{ id: 'candidate-2', version: 1 }] } })
    expect(await screen.findByText('等待重生成')).toBeVisible()
    expect(screen.getByText(/已安排 1 道拒绝题重生成/)).toBeVisible()
    expect(screen.getByText(/本卷尚未登记到试卷库/)).toBeVisible()
    expect(screen.queryByText(/在试卷库可见/)).not.toBeInTheDocument()
  })

  it('逐题拒绝必须填写建议，拒绝后返回本卷且不立即生成', async () => {
    const state = serve([row(1)])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '审核题目' }))
    await user.click(await screen.findByRole('button', { name: '拒绝候选' }))
    expect(screen.getByRole('button', { name: '确认拒绝' })).toBeDisabled()
    await user.type(screen.getByLabelText('拒绝原因'), '修正符号')
    await user.click(screen.getByRole('button', { name: '确认拒绝' }))
    expect(await screen.findByText('修改建议：修正符号')).toBeVisible()
    expect(state.writes.map((write) => write.action)).toEqual(['reject'])
    await confirmPaper(user)
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['reject', 'paper']))
    expect((state.writes[1].body as PaperApprovalDto).items).toEqual([])
  })

  it('试卷模式下通过一题后自动打开下一道待审题', async () => {
    const state = serve([row(1), row(2)])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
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

  it('通过本卷最后一道待审题后回到概览，可用空快照登记试卷库', async () => {
    const state = serve([row(1)])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '审核题目' }))
    await user.click(await screen.findByRole('button', { name: '通过并保存' }))
    await waitFor(() => expect(state.writes.map((write) => write.action)).toEqual(['approve']))
    expect(await screen.findByRole('button', { name: '通过试卷' })).toBeVisible()
    expect(screen.queryByLabelText('候选题编辑')).toBeNull()
    const contextCount = state.contexts.length
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    expect(await screen.findByRole('button', { name: '确认登记试卷库' })).toBeEnabled()
    expect(screen.getByRole('dialog')).toHaveTextContent('登记《数学试卷》到试卷库？')
    expect(screen.getByRole('dialog')).not.toHaveTextContent('将通过 0 道题')
    expect(state.writes).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: '确认登记试卷库' }))
    expect(await screen.findByText('试卷已登记，在试卷库可见。')).toBeVisible()
    expect(state.writes[1]).toEqual({ action: 'paper', body: { items: [], rejected_items: [] } })
    expect(state.contexts).toHaveLength(contextCount)
  })

  it('全部已通过仍读取完整分页；登记确认可取消且不重复批准题目', async () => {
    const state = serve(Array.from({ length: 101 }, (_, index) => row(index + 1, { status: 'approved', review_route: 'approved' })))
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过试卷' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    await screen.findByRole('button', { name: '确认登记试卷库' })
    expect(state.reads.some((query) => query.includes('page=2&page_size=100'))).toBe(true)
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '返回' }))
    expect(state.writes).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    await user.dblClick(await screen.findByRole('button', { name: '确认登记试卷库' }))
    expect(await screen.findByText('试卷已登记，在试卷库可见。')).toBeVisible()
    expect(state.writes).toEqual([{ action: 'paper', body: { items: [], rejected_items: [] } }])
    expect(state.contexts).toHaveLength(0)
  })

  it.each(['queued', 'running'] as const)('空快照但后页仍有 %s 题目时等待生成后复审，不提交登记', async (regeneration_status) => {
    const state = serve([
      ...Array.from({ length: 100 }, (_, index) => row(index + 1, { status: 'approved', review_route: 'approved' })),
      rejected(101, { regeneration_status }),
    ])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过试卷' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('本卷仍有题目正在等待重生成或重生成中，请等待生成完成并人工复审后再登记试卷库。')
    expect(screen.queryByRole('button', { name: '确认登记试卷库' })).not.toBeInTheDocument()
    expect(state.reads.some((query) => query.includes('page=2&page_size=100'))).toBe(true)
    expect(state.writes).toHaveLength(0)
    expect(state.contexts).toHaveLength(0)
  })

  it('没有已批准题时不提供空快照登记', async () => {
    const state = serve([])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过试卷' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('本卷尚无已批准题目，不能登记试卷库。')
    expect(state.writes).toHaveLength(0)
  })

  it('全部题目已确认关联已有题时也可空快照登记，不重复批准', async () => {
    const state = serve([row(1, { status: 'duplicate', review_route: 'approved' })])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过试卷' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    await user.click(await screen.findByRole('button', { name: '确认登记试卷库' }))
    expect(await screen.findByText('试卷已登记，在试卷库可见。')).toBeVisible()
    expect(state.writes).toEqual([{ action: 'paper', body: { items: [], rejected_items: [] } }])
    expect(state.contexts).toHaveLength(0)
  })

  it('PDF 部分通过已登记时仍显示拒绝题重生成与人工复审提示', async () => {
    serve([row(1), rejected(2)])
    server.use(http.post(`${BASE}/reviews/papers/:paper/approve`, () => HttpResponse.json({
      approved: 1, regeneration_queued: 1, paper_registered: true,
    } satisfies PaperApprovalResultDto)))
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await confirmPaper(user)
    expect(await screen.findByText(/试卷已登记，在试卷库可见/)).toHaveTextContent('已安排 1 道拒绝题重生成，新结果仍需人工复审。')
  })

  it('待复核的暂准题仍提交审核快照，批准后按服务端结果告知登记成功', async () => {
    const state = serve([row(1, { status: 'approved', review_route: 'provisional' })])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await confirmPaper(user)
    expect(await screen.findByText('已通过 1 道题，试卷已登记，在试卷库可见。')).toBeVisible()
    expect(state.writes).toEqual([{ action: 'paper', body: { items: [{ id: 'candidate-1', version: 1 }], rejected_items: [] } }])
  })

  it('仍有生成中题目时允许通过待审题，但不声称已登记', async () => {
    const state = serve([row(1), rejected(2, { regeneration_status: 'running' })])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await confirmPaper(user)
    expect(await screen.findByText(/已通过 1 道题，已安排 0 道拒绝题重生成/)).toHaveTextContent('本卷尚未登记到试卷库')
    expect(screen.queryByText(/在试卷库可见/)).not.toBeInTheDocument()
    expect((state.writes[0].body as PaperApprovalDto).rejected_items).toEqual([])
  })

  it('空快照返回未登记时仅提示查看审核及重生成进度，不推断入库成功', async () => {
    serve([row(1, { status: 'approved', review_route: 'approved' })])
    const bodies: unknown[] = []
    server.use(http.post(`${BASE}/reviews/papers/:paper/approve`, async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json({ approved: 0, regeneration_queued: 0, paper_registered: false } satisfies PaperApprovalResultDto)
    }))
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过试卷' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    await user.click(await screen.findByRole('button', { name: '确认登记试卷库' }))
    expect(await screen.findByText(/本卷尚未登记到试卷库/)).toHaveTextContent('审核／重生成进度')
    expect(screen.queryByText(/在试卷库可见|已通过 0 道题/)).not.toBeInTheDocument()
    expect(bodies).toEqual([{ items: [], rejected_items: [] }])
  })

  it.each([
    ['冲突', 409, { error: { code: 'CONFLICT', message: '待审集合已变化' } }],
    ['缺少登记结果', 200, { approved: 0, regeneration_queued: 0 }],
    ['登记结果类型不符', 200, { approved: 0, regeneration_queued: 0, paper_registered: 'false' }],
    ['处理数量不符', 200, { approved: 1, regeneration_queued: 0, paper_registered: true }],
  ])('空快照提交%s时刷新状态且不自动重试、不提示成功', async (_name, status, response) => {
    const state = serve([row(1, { status: 'approved', review_route: 'approved' })])
    let writes = 0
    server.use(http.post(`${BASE}/reviews/papers/:paper/approve`, () => {
      writes += 1
      return HttpResponse.json(response, { status })
    }))
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await waitFor(() => expect(screen.getByRole('button', { name: '通过试卷' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    await screen.findByRole('button', { name: '确认登记试卷库' })
    const readCount = state.reads.length
    await user.click(screen.getByRole('button', { name: '确认登记试卷库' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('提交结果未确认，不会自动重试。')
    await waitFor(() => expect(state.reads.length).toBeGreaterThan(readCount))
    expect(writes).toBe(1)
    expect(screen.queryByText(/在试卷库可见/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '确认登记试卷库' })).not.toBeInTheDocument()
  })

  it('拒绝一题后也自动打开下一道待审题', async () => {
    const state = serve([row(1), row(2)])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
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
    const view = render(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    await waitFor(() => expect(screen.getByLabelText('修改建议')).toBeEnabled())
    expect(screen.getByRole('button', { name: '保存修改建议' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: '通过并保存' })).toBeNull()
    await user.type(screen.getByLabelText('修改建议'), '请保留根号范围')
    await user.click(screen.getByRole('button', { name: '保存修改建议' }))
    expect(await screen.findByText('修改建议：请保留根号范围')).toBeVisible()
    expect(state.writes.map((write) => write.action)).toEqual(['suggestion'])
    view.unmount()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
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
      render(<PaperReviewCenter initialPaperId={PAPER} />)
      if (history) {
        await waitFor(() => expect(screen.getByLabelText('题目状态')).toBeEnabled())
        await user.selectOptions(screen.getByLabelText('题目状态'), 'history')
      }
      await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
      const list = await screen.findByRole('list', { name: '题目选项' })
      const renderedOptions = within(list).getAllByRole('listitem')
      expect(renderedOptions).toHaveLength(2)
      expect(renderedOptions[0]).toHaveTextContent('A. 正数')
      expect(renderedOptions[1]).toHaveTextContent('B. 负数')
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
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await screen.findByText('重生成完成，待复审')
    await user.selectOptions(screen.getByLabelText('题目状态'), 'history')
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    await waitFor(() => expect(screen.getByLabelText('修改建议')).toHaveAttribute('readonly'))
    expect(screen.queryByRole('button', { name: '保存修改建议' })).toBeNull()
    expect(screen.queryByRole('button', { name: '重试单题重生成' })).toBeNull()
    expect(screen.queryByRole('button', { name: '通过并保存' })).toBeNull()
  })

  it('新生成题回到原工作台复审，不继承整卷通过', async () => {
    const state = serve([row(10, { regenerated_from_id: 'candidate-2' })])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '审核题目' }))
    expect(await screen.findByText(/这是按修改建议重新生成的候选题/)).toBeVisible()
    expect(screen.getByRole('button', { name: '通过并保存' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '本卷全部通过' })).toBeNull()
    expect(state.writes).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: '返回本卷' }))
    expect(await screen.findByText('重生成完成，待复审')).toBeVisible()
  })

  it('失败后只显式重试单题，并提交当前版本和保存的建议', async () => {
    const state = serve([rejected(2, { regeneration_status: 'failed', regeneration_error: '模型超时' })])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '查看拒绝记录' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '重试单题重生成' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '重试单题重生成' }))
    expect(state.writes).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: '确认重试' }))
    expect(await screen.findByText('等待重生成')).toBeVisible()
    expect(state.writes).toEqual([{ action: 'regenerate', body: { version: 1, reason: '请修正分母识别' } }])
  })

  it('缺修改建议阻止整卷生成，不把拒绝当通过', async () => {
    const state = serve([row(1), rejected(2, { rejection_reason: ' ' })])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '通过试卷' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('缺少修改建议')
    expect(state.writes).toHaveLength(0)
  })

  it('读取完整 101 题分页后以单个卷级请求提交，不按前端页截断', async () => {
    const state = serve(Array.from({ length: 101 }, (_, index) => index === 100 ? rejected(index + 1) : row(index + 1)))
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await confirmPaper(user)
    await waitFor(() => expect(state.writes).toHaveLength(1))
    const body = state.writes[0].body as PaperApprovalDto
    expect(body.items).toHaveLength(100)
    expect(body.rejected_items).toEqual([{ id: 'candidate-101', version: 1 }])
    expect(state.reads.some((query) => query.includes('page=2&page_size=100'))).toBe(true)
  })

  it('版本变化或不完整材料阻止确认', async () => {
    const state = serve([row(1)])
    server.use(http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(context(row(1, { version: 2 })))))
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '通过试卷' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('版本或审核状态发生变化')
    await user.click(screen.getByRole('button', { name: '关闭' }))
    const broken = context(row(1))
    broken.candidate.bundle_hash = 'a'.repeat(64)
    broken.candidate.content_hash = null
    server.use(http.get(`${BASE}/question-candidates/:id/review-context`, () => HttpResponse.json(broken)))
    await user.click(screen.getByRole('button', { name: '通过试卷' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('材料摘要不完整')
    expect(state.writes).toHaveLength(0)
  })

  it('取消预检后忽略迟到响应，不再弹出确认框或提交', async () => {
    const state = serve([row(1)])
    server.use(http.get(`${BASE}/question-candidates/:id/review-context`, async () => { await delay(100); return HttpResponse.json(context(row(1))) }))
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
    await user.click(await screen.findByRole('button', { name: '通过试卷' }))
    await user.click(screen.getByRole('button', { name: '取消核对' }))
    await delay(150)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(state.writes).toHaveLength(0)
  })

  it('未保存建议返回时需确认，不静默丢失编辑', async () => {
    serve([rejected(2)])
    const user = userEvent.setup()
    render(<PaperReviewCenter initialPaperId={PAPER} />)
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
    render(<PaperReviewCenter initialPaperId={PAPER} />)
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
  })
})
