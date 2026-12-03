// 模块职责：前端自动化测试（frontend/tests/integration/review-workbench.test.tsx）。

import { screen, waitFor } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const reviewItem = {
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
}
const reviewContext = {
  candidate: {
    id: 'candidate-1',
    status: 'review_required',
    question_type: 'choice',
    stem_text: '已知集合 A…',
    options_json: { A: '1', B: '2' },
    answer_text: 'A',
    solution_text: '解析正文',
    formulas: null,
    figures: null,
    content_fingerprint: 'a'.repeat(64),
    embedding_status: 'ready',
    version: 1,
    hard_gate_failed: true,
    duplicate_of_question_id: null,
    question_no: '12',
    page_range: { start: 1, end: 1 },
    markdown_span: { start: 0, end: 20 },
    block_ids: ['block-1'],
    split_evidence: {
      content_markdown: '## 12\n已知集合 A…',
      hard_gate_reasons: ['missing_figure_reference'],
    },
    duplicate_evidence: null,
  },
  paper: {
    id: 'paper-1',
    paper_title: '2026年徐汇期末',
    standard_file_id: null,
  },
  formal_question: null,
  source: {
    page_range: { start: 1, end: 1 },
    markdown_span: { start: 0, end: 20 },
    block_ids: ['block-1'],
  },
  relation_id: null,
}

const secondReviewItem = {
  ...reviewItem,
  id: 'candidate-2',
  stem_text: '第二道候选题',
  question_no: '13',
}

function contextFor(id: string, stem: string) {
  return {
    ...reviewContext,
    candidate: {
      ...reviewContext.candidate,
      id,
      stem_text: stem,
      question_no: id === 'candidate-1' ? '12' : '13',
    },
  }
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/reviews`, () =>
      HttpResponse.json({ items: [reviewItem], total: 1, page: 1, page_size: 20 }),
    ),
    http.get(`${BASE}/question-candidates/:candidateId/review-context`, () =>
      HttpResponse.json(reviewContext),
    ),
  )
})

describe('review workbench', () => {
  it('opens the first candidate and returns to the queue without showing the solution', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    expect(await screen.findByLabelText('候选题编辑')).toBeVisible()
    expect(screen.getByLabelText('来源对照')).toBeVisible()
    expect(screen.queryByLabelText('审核队列')).not.toBeInTheDocument()
    expect(screen.queryByText('解析正文')).not.toBeVisible()
    expect(screen.getByRole('button', { name: '编辑题目' })).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('button', { name: '编辑题干源码' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '选择题目 · 批量处理' }))

    expect(await screen.findByLabelText('审核队列')).toBeVisible()
    expect(screen.queryByLabelText('候选题编辑')).not.toBeInTheDocument()
  })

  it('prompts before leaving a dirty candidate', async () => {
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    // 默认只读：先点「编辑题干源码」才拿得到这个字段的输入框。
    await user.click(await screen.findByRole('button', { name: '编辑题目' }))
    await user.click(await screen.findByRole('button', { name: '编辑题干源码' }))
    await user.type(screen.getByLabelText('题干'), '修改')
    await user.click(screen.getByRole('button', { name: '收起编辑' }))
    expect(screen.getByLabelText('题干预览')).toHaveTextContent('修改')
    await user.click(screen.getByRole('button', { name: '下一题' }))

    expect(screen.getByText('当前修改尚未保存')).toBeVisible()
    expect(screen.getByRole('button', { name: '保存并继续' })).toBeVisible()
    expect(screen.getByRole('button', { name: '放弃修改' })).toBeVisible()
  })

  it('ignores a stale detail response after selecting another candidate', async () => {
    server.use(
      http.get(`${BASE}/reviews`, () =>
        HttpResponse.json({ items: [reviewItem, secondReviewItem], total: 2, page: 1, page_size: 20 }),
      ),
      http.get(`${BASE}/question-candidates/:candidateId/review-context`, async ({ params }) => {
        if (params.candidateId === 'candidate-1') await delay(150)
        if (params.candidateId === 'candidate-2') await delay(80)
        return HttpResponse.json(
          contextFor(String(params.candidateId), params.candidateId === 'candidate-1' ? '第一道候选题' : '第二道候选题'),
        )
      }),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    await user.click(await screen.findByRole('button', { name: '选择题目 · 批量处理' }))
    await user.click(await screen.findByRole('button', { name: /第二道候选题/ }))
    expect(screen.queryByRole('button', { name: '通过并保存' })).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByLabelText('题干')).toHaveTextContent('第二道候选题'))
    await delay(180)

    expect(screen.getByLabelText('题干')).toHaveTextContent('第二道候选题')
  })

  it('resets the rejection form when the selected candidate changes', async () => {
    server.use(
      http.get(`${BASE}/reviews`, () =>
        HttpResponse.json({ items: [reviewItem, secondReviewItem], total: 2, page: 1, page_size: 20 }),
      ),
      http.get(`${BASE}/question-candidates/:candidateId/review-context`, ({ params }) =>
        HttpResponse.json(contextFor(String(params.candidateId), String(params.candidateId) === 'candidate-1' ? '第一道候选题' : '第二道候选题')),
      ),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    await user.click(await screen.findByRole('button', { name: '拒绝候选' }))
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    await user.type(screen.getByLabelText('拒绝原因'), '只属于第一题')
    await user.click(screen.getByRole('button', { name: '选择题目 · 批量处理' }))
    await user.click(await screen.findByRole('button', { name: /第二道候选题/ }))

    await waitFor(() => expect(screen.getByLabelText('题干')).toHaveTextContent('第二道候选题'))
    expect(screen.queryByLabelText('拒绝原因')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '编辑题目' })).toHaveAttribute('aria-expanded', 'false')
  })

  it('requires looking up a different formal question before linking a duplicate', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:candidateId/review-context`, () =>
        HttpResponse.json({
          ...reviewContext,
          formal_question: {
            id: 'current-question',
            question_number: 10,
            question_type: 'choice',
            stem_text: '当前候选对应的正式题',
            options_json: null,
            answer_text: null,
            solution_text: null,
            quality_status: 'provisional',
            version: 1,
          },
        }),
      ),
      http.get(`${BASE}/questions/target-question`, () =>
        HttpResponse.json({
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
        }),
      ),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    await user.click(await screen.findByRole('button', { name: '关联相似题' }))
    expect(screen.getByLabelText('目标题目 UUID')).toHaveValue('')
    expect(screen.getByRole('button', { name: '确认关联重复题' })).toBeDisabled()

    await user.type(screen.getByLabelText('目标题目 UUID'), 'target-question')
    await user.click(screen.getByRole('button', { name: '查询题目' }))

    expect(await screen.findByText('真正的重复目标题')).toBeVisible()
    expect(screen.queryByText('题目编号 99')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '确认关联重复题' })).toBeEnabled()
  })

  it('单题和选中题批量拒绝均要求非空修改建议', async () => {
    const rejected: unknown[] = []
    server.use(
      http.post(`${BASE}/question-candidates/candidate-1/reject`, async ({ request }) => {
        rejected.push(await request.json())
        return HttpResponse.json({ ...reviewContext.candidate, status: 'rejected' })
      }),
      http.post(`${BASE}/reviews/batch`, async ({ request }) => {
        rejected.push(await request.json())
        return HttpResponse.json({ action: 'reject', processed: 1 })
      }),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)
    await user.click(await screen.findByRole('button', { name: '拒绝候选' }))
    expect(screen.getByRole('button', { name: '确认拒绝' })).toBeDisabled()
    await user.type(screen.getByLabelText('拒绝原因'), '修正根号范围')
    await user.click(screen.getByRole('button', { name: '确认拒绝' }))
    await waitFor(() => expect(rejected).toHaveLength(1))
    expect(rejected[0]).toMatchObject({ reason: '修正根号范围' })
    await user.click(await screen.findByRole('button', { name: '选择题目 · 批量处理' }))
    await user.click(screen.getByRole('checkbox', { name: /选择/ }))
    await user.click(screen.getByRole('button', { name: /批量拒绝/ }))
    expect(await screen.findByRole('button', { name: '确认拒绝' })).toBeDisabled()
    await user.type(screen.getByLabelText('拒绝原因'), '补全题干')
    await waitFor(() => expect(screen.getByRole('button', { name: '确认拒绝' })).toBeEnabled())
    await user.click(await screen.findByRole('button', { name: '确认拒绝' }))
    await waitFor(() => expect(rejected).toHaveLength(2))
    expect(rejected[1]).toMatchObject({ action: 'reject', reason: '补全题干' })
  })

  it('loads the requested review page instead of stopping at the first twenty items', async () => {
    server.use(
      http.get(`${BASE}/reviews`, ({ request }) => {
        const page = Number(new URL(request.url).searchParams.get('page') || '1')
        const item = page === 1 ? reviewItem : secondReviewItem
        return HttpResponse.json({ items: [item], total: 21, page, page_size: 20 })
      }),
      http.get(`${BASE}/question-candidates/:candidateId/review-context`, ({ params }) =>
        HttpResponse.json(contextFor(String(params.candidateId), String(params.candidateId) === 'candidate-1' ? reviewItem.stem_text : secondReviewItem.stem_text)),
      ),
    )
    const user = userEvent.setup()
    render(<ReviewWorkbench />)

    await user.click(await screen.findByRole('button', { name: '选择题目 · 批量处理' }))
    await screen.findByRole('button', { name: /已知集合 A/ })
    await user.click(screen.getByRole('button', { name: '下一页' }))

    expect(await screen.findByRole('button', { name: /第二道候选题/ })).toBeVisible()
    expect(screen.getByText('第 2 / 2 页 · 共 21 条')).toBeVisible()
  })
})

it('retains manually edited content when recognition evidence arrives late and save conflicts', async () => {
  const recognition_review = { comparison_status: 'conflicted', recheck_status: 'uncertain', unresolved_count: 1, suggestion_source: 'recheck', evidence_path: '/question-candidates/candidate-1/recognition-review' }
  server.use(
    http.get(`${BASE}/question-candidates/:candidateId/review-context`, () => HttpResponse.json({ ...reviewContext, candidate: { ...reviewContext.candidate, recognition_review } })),
    http.get(`${BASE}/question-candidates/:candidateId/recognition-review`, async () => {
      await delay(150)
      return HttpResponse.json({ candidate_version: 1, question_key: 'q1', a: {}, b: {}, comparison: null, recheck: { suggestion: { stem_markdown: '迟到模型建议' } } })
    }),
    http.patch(`${BASE}/question-candidates/:candidateId`, () => HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: 'conflict' } }, { status: 409 })),
  )
  const user = userEvent.setup()
  render(<ReviewWorkbench />)
  await user.click(await screen.findByText('识别证据：A/B 原文、MinerU、冲突与耗时'))
  await user.click(screen.getByRole('button', { name: '编辑题目' }))
  await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
  const field = screen.getByRole('textbox', { name: '题干' })
  await user.clear(field)
  await user.type(field, '人工修订应保留')
  await screen.findByText('A · 独立视觉识别原文')
  expect(field).toHaveValue('人工修订应保留')
  await user.click(screen.getByRole('button', { name: '保存修改' }))
  expect(await screen.findByText('候选题已被其他操作更新')).toBeVisible()
  expect(field).toHaveValue('人工修订应保留')
})

it('keeps content provenance read-only: editing a draft never sends provenance in the PATCH', async () => {
  // 来源由后端按内容哈希冻结；前端只展示，草稿修改不得把它写回内容补丁。
  const provenance = {
    answer: { source: 'ai_generated', content_hash: 'a'.repeat(64), model_name: 'review-model' },
    solution: { source: 'original', content_hash: 'b'.repeat(64) },
  }
  let patch: Record<string, unknown> | null = null
  server.use(
    http.get(`${BASE}/question-candidates/:candidateId/review-context`, () => HttpResponse.json({
      ...reviewContext,
      candidate: { ...reviewContext.candidate, content_provenance: provenance },
    })),
    http.patch(`${BASE}/question-candidates/:candidateId`, async ({ request }) => {
      patch = await request.json() as Record<string, unknown>
      return HttpResponse.json({ ...reviewContext.candidate, content_provenance: provenance })
    }),
  )
  const user = userEvent.setup()
  render(<ReviewWorkbench />)

  // 来源标签在「答案与解析」折叠区里，先展开再看。
  await user.click(await screen.findByText('答案与解析'))
  expect(await screen.findByText('AI 自动生成')).toBeVisible()
  expect(screen.getByText('原文识别')).toBeVisible()

  await user.click(screen.getByRole('button', { name: '编辑题目' }))
  await user.click(screen.getByRole('button', { name: '展开答案与解析' }))
  await user.click(screen.getByRole('button', { name: '编辑答案源码' }))
  const answer = screen.getByRole('textbox', { name: '答案' })
  await user.clear(answer)
  await user.type(answer, '人工改写的答案')

  // 草稿一改，旧 AI 标签必须让位给「未保存修改」，不能继续冒充 AI 生成。
  expect(screen.queryByText('AI 自动生成')).not.toBeInTheDocument()
  expect(screen.getAllByText('未保存修改').length).toBeGreaterThan(0)

  await user.click(screen.getByRole('button', { name: '保存修改' }))
  await waitFor(() => expect(patch).not.toBeNull())
  const sent = patch as unknown as Record<string, unknown>
  expect(sent).not.toHaveProperty('content_provenance')
  expect(JSON.stringify(sent)).not.toContain('content_hash')
  expect(JSON.stringify(sent)).not.toContain('ai_generated')
  expect(sent.answer_text).toBe('人工改写的答案')
})
