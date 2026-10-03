// 模块职责：前端自动化测试（frontend/tests/integration/paper-review.test.tsx）。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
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

function serve(count: number, failSecond = false) {
  const submitted: { action: string; items: { id: string }[] }[] = []
  const requested: string[] = []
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
      if (failSecond && submitted.length === 2) return HttpResponse.json({ error: { code: 'CONFLICT', message: '版本已变化' } }, { status: 409 })
      approved += body.items.length
      return HttpResponse.json({ action: body.action, processed: body.items.length })
    }),
  )
  return { submitted, requested }
}

describe('本卷全部通过', () => {
  it('只按明确 paper_id 跨页读取并按 100 条分块提交，其他试卷不被包括', async () => {
    const calls = serve(101)
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId="paper-1" />)
    await screen.findByLabelText('候选题编辑')
    await user.click(screen.getByRole('button', { name: '本卷全部通过' }))
    expect(await screen.findByText(/本卷共有 101 道待审题/)).toBeVisible()
    expect(screen.getByRole('dialog')).toHaveTextContent('数学试卷')
    expect(calls.requested).toEqual(expect.arrayContaining([expect.stringContaining('page=2&page_size=100&paper_id=paper-1')]))
    expect(calls.submitted).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: '确认本卷全部通过' }))
    expect(await screen.findByRole('status')).toHaveTextContent('已通过 101 道题')
    expect(calls.submitted.map((call) => call.items.length)).toEqual([100, 1])
    expect(calls.submitted.every((call) => call.action === 'approve' && call.items.every((entry) => entry.id !== 'candidate-999'))).toBe(true)
  })
  it('取消旧卷预检并切换试卷时忽略迟到响应', async () => {
    const calls = serve(1)
    server.use(http.get(`${BASE}/reviews`, async ({ request }) => {
      const url = new URL(request.url)
      if (url.searchParams.get('paper_id') === 'paper-1' && url.searchParams.get('page_size') === '100') await delay(120)
      const paper = url.searchParams.get('paper_id')
      const all = paper === 'paper-1' ? [item(1)] : paper === 'paper-2' ? [item(999, 'paper-2')] : [item(1), item(999, 'paper-2')]
      return HttpResponse.json({ items: all, total: all.length, page: 1, page_size: Number(url.searchParams.get('page_size') || 20) })
    }))
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId="paper-1" />)
    await screen.findByLabelText('候选题编辑')
    await user.click(screen.getByRole('button', { name: '本卷全部通过' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('正在读取')
    await user.click(screen.getByRole('button', { name: '取消' }))
    await user.click(screen.getByRole('button', { name: '选择题目 · 批量处理' }))
    await user.click(screen.getByRole('button', { name: '查看全部试卷' }))
    await user.click(await screen.findByRole('button', { name: /其他试卷/ }))
    await delay(180)
    expect(screen.queryByRole('dialog', { name: /本卷全部通过/ })).not.toBeInTheDocument()
    expect(calls.submitted).toHaveLength(0)
  })


  it('当前题未保存时阻止预检和提交', async () => {
    const calls = serve(2)
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId="paper-1" />)
    await user.click(await screen.findByRole('button', { name: '编辑题目' }))
    await user.click(await screen.findByRole('button', { name: '编辑题干源码' }))
    await user.type(screen.getByLabelText('题干'), '修改')
    await user.click(screen.getByRole('button', { name: '本卷全部通过' }))
    expect(screen.getByRole('alert')).toHaveTextContent('未保存的修改')
    expect(screen.queryByRole('dialog', { name: /本卷全部通过/ })).not.toBeInTheDocument()
    expect(calls.requested.filter((query) => query.includes('page_size=100'))).toHaveLength(0)
    expect(calls.submitted).toHaveLength(0)
  })

  it('第二块失败时只承认已确认的 100 题，重新读取实际待审数且不重试', async () => {
    const calls = serve(101, true)
    const user = userEvent.setup()
    render(<ReviewWorkbench initialPaperId="paper-1" />)
    await screen.findByLabelText('候选题编辑')
    await user.click(screen.getByRole('button', { name: '本卷全部通过' }))
    await screen.findByText(/本卷共有 101 道待审题/)
    await user.click(screen.getByRole('button', { name: '确认本卷全部通过' }))
    await waitFor(() => expect(screen.getAllByRole('alert').some((node) => node.textContent?.includes('已确认成功至少 100 题；当前本卷仍有 1 道待审'))).toBe(true))
    expect(calls.submitted.map((call) => call.items.length)).toEqual([100, 1])
  })
})
