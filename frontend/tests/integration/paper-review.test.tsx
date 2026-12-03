// 模块职责：前端自动化测试（frontend/tests/integration/paper-review.test.tsx）。

import { screen, waitFor } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const item = (index: number, paperId = 'paper-1') => ({
  id: `candidate-${index}`, review_route: 'required', status: 'review_required', question_type: 'choice',
  stem_text: `第 ${index} 题`, question_no: String(index), paper_id: paperId,
  paper_title: paperId === 'paper-1' ? '数学试卷' : '其他试卷', question_id: null,
  quality_status: null, question_version: null, version: 1,
})
const context = (index: number, paperId = 'paper-1') => ({
  candidate: {
    id: `candidate-${index}`, status: 'review_required', question_type: 'choice', stem_text: `第 ${index} 题`,
    options_json: null, answer_text: null, solution_text: null, formulas: null, figures: null,
    content_fingerprint: 'a'.repeat(64), embedding_status: null, version: 1,
    hard_gate_failed: false, duplicate_of_question_id: null,
  },
  paper: { id: paperId, paper_title: paperId === 'paper-1' ? '数学试卷' : '其他试卷', standard_file_id: null, source_url: null },
  formal_question: null, source: { page_range: null, markdown_span: null, block_ids: null }, relation_id: null,
})

function serve(count: number) {
  const submitted: { action: string; items: { id: string; version?: number }[] }[] = []
  const requested: string[] = []
  // 卷级登记接口在新语义下不应再被前端调用；这里记录调用以便断言。
  const paperWrites: unknown[] = []
  let approved = 0
  server.use(
    http.get(`${BASE}/reviews`, ({ request }) => {
      const url = new URL(request.url)
      requested.push(url.search)
      const paper = url.searchParams.get('paper_id')
      const page = Number(url.searchParams.get('page') || 1)
      const pageSize = Number(url.searchParams.get('page_size') || 20)
      const first = Array.from({ length: count - approved }, (_, offset) => item(offset + approved + 1))
      const all = paper === 'paper-1' ? first : paper === 'paper-2' ? [item(999, 'paper-2')] : [...first, item(999, 'paper-2')]
      return HttpResponse.json({ items: all.slice((page - 1) * pageSize, page * pageSize), total: all.length, page, page_size: pageSize })
    }),
    http.get(`${BASE}/question-candidates/:candidateId/review-context`, ({ params }) => {
      const index = Number(String(params.candidateId).replace('candidate-', ''))
      return HttpResponse.json(context(index, index === 999 ? 'paper-2' : 'paper-1'))
    }),
    http.post(`${BASE}/reviews/batch`, async ({ request }) => {
      const body = await request.json() as { action: string; items: { id: string }[] }
      submitted.push(body)
      approved += body.items.length
      return HttpResponse.json({ action: body.action, processed: body.items.length })
    }),
    // 单题通过走候选端点，不经过卷级接口。
    http.post(`${BASE}/question-candidates/:candidateId/approve`, async ({ request, params }) => {
      const body = await request.json() as { version: number }
      submitted.push({ action: 'approve', items: [{ id: String(params.candidateId), version: body.version }] })
      approved += 1
      return HttpResponse.json({ question: { id: `question-${params.candidateId}`, version: body.version } })
    }),
    http.post(`${BASE}/reviews/papers/:paper/approve`, async ({ request }) => {
      paperWrites.push(await request.json())
      return HttpResponse.json({ approved: 0, regeneration_queued: 0, paper_registered: true })
    }),
  )
  return { submitted, requested, paperWrites }
}

describe('逐题审核自动登记（无整卷动作）', () => {
  it('不再提供「本卷全部通过」入口，也不预读整卷分页', async () => {
    const calls = serve(101)
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId="paper-1" />)
    await screen.findByLabelText('候选题编辑')

    expect(screen.queryByRole('button', { name: '本卷全部通过' })).toBeNull()
    expect(screen.queryByRole('button', { name: '通过试卷' })).toBeNull()
    expect(screen.queryByRole('button', { name: /确认本卷全部通过/ })).toBeNull()

    // 页面普通分页照常，但绝不为了「核对整卷」预读 100 条分页。
    expect(calls.requested).not.toEqual(expect.arrayContaining([expect.stringContaining('page_size=100')]))
    expect(calls.requested.every((query) => !query.includes('page_size=100'))).toBe(true)
    expect(calls.submitted).toHaveLength(0)
    expect(calls.paperWrites).toHaveLength(0)

    // 翻页仍按普通页大小请求，不因翻页推断整卷完成或登记。
    await user.click(screen.getByRole('button', { name: '选择题目 · 批量处理' }))
    await screen.findByRole('button', { name: /第 1 题/ })
    expect(screen.queryByText(/已登记|在试卷库可见/)).toBeNull()
    expect(calls.paperWrites).toHaveLength(0)
  })

  it('普通分页按 20 条请求，翻页不会伪报已入库', async () => {
    const calls = serve(21)
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId="paper-1" />)
    await screen.findByLabelText('候选题编辑')
    await user.click(screen.getByRole('button', { name: '选择题目 · 批量处理' }))
    await screen.findByRole('button', { name: /第 1 题/ })
    await user.click(screen.getByRole('button', { name: '下一页' }))
    await screen.findByRole('button', { name: /第 21 题/ })

    expect(calls.requested).toEqual(expect.arrayContaining([expect.stringContaining('paper_id=paper-1')]))
    expect(calls.requested.filter((query) => query.includes('page_size=100'))).toHaveLength(0)
    expect(calls.requested.some((query) => query.includes('page=2'))).toBe(true)
    expect(calls.paperWrites).toHaveLength(0)
    expect(screen.queryByText(/试卷已登记|在试卷库可见/)).toBeNull()
  })

  it('编辑当前题不会触发整卷核对弹窗或卷级请求', async () => {
    const calls = serve(2)
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId="paper-1" />)
    await user.click(await screen.findByRole('button', { name: '编辑题目' }))
    await user.click(await screen.findByRole('button', { name: '编辑题干源码' }))
    await user.type(screen.getByLabelText('题干'), '修改')

    expect(screen.queryByRole('dialog', { name: /本卷全部通过/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(calls.requested.filter((query) => query.includes('page_size=100'))).toHaveLength(0)
    expect(calls.submitted).toHaveLength(0)
    expect(calls.paperWrites).toHaveLength(0)
  })

  it('通过当前题后自动打开下一道待审题，不发起卷级登记', async () => {
    const calls = serve(2)
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId="paper-1" />)
    await screen.findByLabelText('候选题编辑')
    await user.click(screen.getByRole('button', { name: '通过并保存' }))

    await waitFor(() => expect(calls.submitted.map((call) => call.action)).toEqual(['approve']))
    await waitFor(() => expect(screen.getByLabelText('候选题编辑')).toBeVisible())
    expect(calls.submitted[0].items).toEqual([{ id: 'candidate-1', version: 1 }])
    expect(calls.paperWrites).toHaveLength(0)
  })
})
