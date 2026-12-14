import { screen, waitFor } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import { QuestionEditor } from '@/features/questions/QuestionEditor'
import type { QuestionDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const note = '【备注】原文给定条件，仅供理解'
const candidate = {
  id: 'candidate-1', status: 'review_required', question_type: 'subjective', stem_text: '求值。',
  options_json: null, answer_text: '1', solution_text: '这是解析正文', notes_text: note,
  formulas: null, figures: [], content_fingerprint: 'a'.repeat(64), embedding_status: 'ready',
  version: 3, hard_gate_failed: false, duplicate_of_question_id: null, question_no: '1',
  page_range: { start: 1, end: 1 }, markdown_span: { start: 0, end: 20 }, block_ids: [],
  split_evidence: {}, duplicate_evidence: null, bundle_hash: 'b'.repeat(64), content_hash: 'c'.repeat(64),
}

function installCandidate() {
  const patches: Record<string, unknown>[] = []
  server.use(
    http.get(`${BASE}/reviews`, () => HttpResponse.json({
      items: [{ ...candidate, paper_id: 'paper-1', paper_title: '原文备注试卷', review_route: 'required', question_id: null }],
      total: 1, page: 1, page_size: 20,
    })),
    http.get(`${BASE}/question-candidates/candidate-1/review-context`, () => HttpResponse.json({
      candidate, paper: { id: 'paper-1', paper_title: '原文备注试卷', standard_file_id: null },
      formal_question: null, source: {}, relation_id: null,
    })),
    // 本例只验内容 PATCH，确认素材接口明确不可用，不能借此绕过批准材料门禁。
    http.get(`${BASE}/question-candidates/candidate-1/source-comparison`, () => HttpResponse.json({ error: { code: 'FILE_NOT_READABLE', message: '离线素材未配置' } }, { status: 503 })),
    http.patch(`${BASE}/question-candidates/candidate-1`, async ({ request }) => {
      const patch = await request.json() as Record<string, unknown>
      patches.push(patch)
      return HttpResponse.json({ ...candidate, ...patch, version: 4 })
    }),
  )
  return patches
}

const question: QuestionDto = {
  id: 'question-1', question_number: 1, question_type: 'subjective', stem_text: '求值。',
  quality_status: 'active', subject: 'math', stage: null, grade: null, difficulty_score: null,
  difficulty_label: null, paper_count: 1, version: 4, created_at: '2026-10-19T00:00:00Z',
  updated_at: '2026-10-19T00:00:00Z', options_json: null, answer_text: '1', solution_text: '这是解析正文',
  notes_text: note, formulas: null, figures: [], content_fingerprint: 'a'.repeat(64), knowledge_points: [],
}

describe('原文备注独立于解析与审核意见', () => {
  it('工作台读取、预览并保存独立备注，不拼入解析，保留乐观锁与材料摘要', async () => {
    const patches = installCandidate()
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    expect(await screen.findByText(note, { selector: 'div' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    expect(screen.getByRole('textbox', { name: '备注' })).toHaveValue(note)
    await user.clear(screen.getByRole('textbox', { name: '备注' }))
    await user.type(screen.getByRole('textbox', { name: '备注' }), '【标注】独立的新原文备注')
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0]).toMatchObject({
      version: 3, solution_text: '这是解析正文', notes_text: '【标注】独立的新原文备注',
      bundle_hash: candidate.bundle_hash, content_hash: candidate.content_hash,
    })
    expect(patches[0]).not.toHaveProperty('ai_review')
    expect(patches[0]).not.toHaveProperty('applied_corrections')
  })

  it('工作台清空备注发送 null，不清除答案解析', async () => {
    const patches = installCandidate()
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '编辑题目' }))
    await user.clear(screen.getByRole('textbox', { name: '备注' }))
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0]).toMatchObject({ notes_text: null, answer_text: '1', solution_text: '这是解析正文' })
  })

  it('正式题编辑读取已有备注，独立保存并可清空，版本不丢', async () => {
    const user = userEvent.setup()
    const onSave = vi.fn()
    render(<QuestionEditor question={question} saving={false} onCancel={() => {}} onSave={onSave} />)
    expect(screen.getByRole('textbox', { name: '备注' })).toHaveValue(note)
    expect(screen.getByRole('textbox', { name: '解析' })).toHaveValue('这是解析正文')
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    expect(onSave).toHaveBeenLastCalledWith(expect.objectContaining({ version: 4, notes_text: note, solution_text: '这是解析正文' }))
    await user.clear(screen.getByRole('textbox', { name: '备注' }))
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    expect(onSave).toHaveBeenLastCalledWith(expect.objectContaining({ version: 4, notes_text: null, solution_text: '这是解析正文' }))
  })

  it('历史未提供备注字段仍可编辑，不从解析或审核意见推断备注', () => {
    const onSave = vi.fn()
    render(<QuestionEditor question={{ ...question, notes_text: undefined }} saving={false} onCancel={() => {}} onSave={onSave} />)
    expect(screen.getByRole('textbox', { name: '备注' })).toHaveValue('')
    expect(screen.getByRole('textbox', { name: '解析' })).toHaveValue('这是解析正文')
  })

  it('工作台与题库详情编辑、展示并保存分析和点睛字段', async () => {
    const richCandidate = {
      ...candidate,
      analysis_text: '先建系。',
      key_point_text: '关键在于坐标系建立。',
    }
    const patches: Record<string, unknown>[] = []
    server.use(
      http.get(`${BASE}/reviews`, () => HttpResponse.json({
        items: [{ ...richCandidate, paper_id: 'paper-1', paper_title: '分析点睛试卷', review_route: 'required', question_id: null }],
        total: 1, page: 1, page_size: 20,
      })),
      http.get(`${BASE}/question-candidates/candidate-1/review-context`, () => HttpResponse.json({
        candidate: richCandidate, paper: { id: 'paper-1', paper_title: '分析点睛试卷', standard_file_id: null },
        formal_question: null, source: {}, relation_id: null,
      })),
      http.get(`${BASE}/question-candidates/candidate-1/source-comparison`, () => HttpResponse.json({ error: { code: 'FILE_NOT_READABLE', message: '离线素材未配置' } }, { status: 503 })),
      http.patch(`${BASE}/question-candidates/candidate-1`, async ({ request }) => {
        const patch = await request.json() as Record<string, unknown>
        patches.push(patch)
        return HttpResponse.json({ ...richCandidate, ...patch, version: 4 })
      }),
    )
    const user = userEvent.setup()
    const workbench = render(<ReviewWorkbench />)
    await user.click(await screen.findByText('答案与解析'))
    expect(screen.getByText('先建系。')).toBeVisible()
    expect(screen.getByText('关键在于坐标系建立。')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.click(screen.getByRole('button', { name: '展开答案与解析' }))
    await user.click(screen.getByRole('button', { name: '编辑分析源码' }))
    expect(screen.getByRole('textbox', { name: '分析' })).toHaveValue('先建系。')
    await user.clear(screen.getByRole('textbox', { name: '分析' }))
    await user.type(screen.getByRole('textbox', { name: '分析' }), '更新后的思路分析')
    await user.click(screen.getByRole('button', { name: '编辑点睛源码' }))
    expect(screen.getByRole('textbox', { name: '点睛' })).toHaveValue('关键在于坐标系建立。')
    await user.clear(screen.getByRole('textbox', { name: '点睛' }))
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0]).toMatchObject({ analysis_text: '更新后的思路分析', key_point_text: null })
    workbench.unmount()

    const onSave = vi.fn()
    const editor = render(
      <QuestionEditor
        question={{ ...question, analysis_text: '题库分析', key_point_text: '题库点睛' }}
        saving={false}
        onCancel={() => {}}
        onSave={onSave}
      />,
    )
    expect(screen.getByRole('textbox', { name: '分析' })).toHaveValue('题库分析')
    expect(screen.getByRole('textbox', { name: '点睛' })).toHaveValue('题库点睛')
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    expect(onSave).toHaveBeenLastCalledWith(expect.objectContaining({
      analysis_text: '题库分析',
      key_point_text: '题库点睛',
    }))
    editor.unmount()
  })
})
