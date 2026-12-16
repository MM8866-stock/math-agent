// 模块职责：前端自动化测试（frontend/tests/integration/question-selection.test.tsx）。

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import { renderAsAdministrator as render, renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'

import { QuestionLibrary } from '@/features/questions/QuestionLibrary'
import type { QuestionDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const firstQuestion: QuestionDto = {
  id: 'q-1',
  question_number: 10231,
  question_type: 'choice',
  stem_text: '已知集合 A，求其子集。',
  quality_status: 'active',
  subject: 'math',
  stage: 'high_school',
  grade: 'grade_10',
  difficulty_score: null,
  difficulty_label: null,
  paper_count: 2,
  version: 1,
  created_at: '2026-07-12T00:00:00Z',
  updated_at: '2026-07-12T00:00:00Z',
  options_json: { A: '选项正文' },
  answer_text: '正确答案',
  solution_text: '完整解析',
  formulas: null,
  figures: null,
  content_fingerprint: 'a'.repeat(64),
  knowledge_points: [],
}
const secondQuestion: QuestionDto = {
  ...firstQuestion,
  id: 'q-2',
  question_number: 10232,
  stem_text: '第二道题：求函数最值。',
}
let items: QuestionDto[]
let deletedIds: string[]

beforeEach(() => {
  items = [firstQuestion, secondQuestion]
  deletedIds = []
  server.use(
    http.get(`${BASE}/questions`, ({ request }) => {
      const params = new URL(request.url).searchParams
      const query = params.get('q') || ''
      const page = Number(params.get('page') || '1')
      const matching = items.filter((item) =>
        item.stem_text.includes(query) || String(item.question_number).includes(query),
      )
      return HttpResponse.json({
        items: matching.slice((page - 1) * 20, page * 20),
        total: matching.length,
        page,
        page_size: 20,
      })
    }),
    http.delete(`${BASE}/questions/:questionId`, ({ params }) => {
      const id = String(params.questionId)
      deletedIds.push(id)
      items = items.filter((item) => item.id !== id)
      return HttpResponse.json({ detached_papers: 2, paper_ids: ['paper-1', 'paper-2'] })
    }),
  )
})

/**
 * 等待列表真正就绪：region 现在始终渲染，必须等 aria-busy 落地后才能交互。
 */
async function waitForListReady() {
  const list = await screen.findByRole('region', { name: '题目列表' })
  await waitFor(() => expect(list).toHaveAttribute('aria-busy', 'false'))
  return list
}

async function enterSelection(user: ReturnType<typeof userEvent.setup>) {
  await waitForListReady()
  await user.click(screen.getByRole('button', { name: '多选' }))
}

function seedTwoPages() {
  items = Array.from({ length: 21 }, (_, index) => ({
    ...firstQuestion,
    id: `q-${index + 1}`,
    question_number: 10231 + index,
    stem_text: `第 ${index + 1} 道题`,
  }))
}

describe('question cards and selection', () => {
  it('shows a navigable mathematical summary without expanding answers or solutions', async () => {
    items = [{ ...firstQuestion, stem_text: '求 $x^2+1$ 的值。' }]
    const { container } = render(<QuestionLibrary />)

    const list = await waitForListReady()
    expect(within(list).queryByRole('heading', { level: 2 })).toBeInTheDocument()
    expect(within(list).getByText('查看详情').closest('a')).toHaveAttribute('href', '/questions/q-1')
    expect(within(list).getByRole('heading', { level: 2 }).closest('a')).toHaveAttribute('href', '/questions/q-1')
    expect(container.querySelector('.katex')).not.toBeNull()
    expect(within(list).getByRole('button', { name: '复制题目 10231 题干' })).toBeVisible()
    expect(screen.queryByText('选项正文')).not.toBeInTheDocument()
    expect(screen.queryByText('正确答案')).not.toBeInTheDocument()
    expect(screen.queryByText('完整解析')).not.toBeInTheDocument()
  })

  it('selects a card instead of navigating while multi-select is active', async () => {
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)

    const list = screen.getByRole('region', { name: '题目列表' })
    expect(within(list).queryByRole('link')).not.toBeInTheDocument()
    await user.click(screen.getByText(firstQuestion.stem_text))
    const checkbox = screen.getByRole('checkbox', { name: '选择题目 10231' })
    expect(checkbox).toBeChecked()
    expect(screen.getByText('已选 1 / 本页 2 道')).toBeVisible()

    checkbox.focus()
    await user.keyboard(' ')
    expect(checkbox).not.toBeChecked()
    expect(screen.getByRole('button', { name: '删除所选（0）' })).toBeDisabled()
  })

  it('supports page-wide select, deselect, clear, and exiting selection mode', async () => {
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)

    await user.click(screen.getByRole('button', { name: '全选本页' }))
    screen.getAllByRole('checkbox').forEach((checkbox) => expect(checkbox).toBeChecked())
    expect(screen.getByText('已选 2 / 本页 2 道')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '取消全选' }))
    expect(screen.getByText('已选 0 / 本页 2 道')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '全选本页' }))
    await user.click(screen.getByRole('button', { name: '清空选择' }))
    expect(screen.getByText('已选 0 / 本页 2 道')).toBeVisible()

    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.click(screen.getByRole('button', { name: '退出多选' }))
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: '题目列表' })).getAllByRole('link', { name: '查看详情' })).toHaveLength(2)
    await user.click(screen.getByRole('button', { name: '多选' }))
    expect(screen.getByText('已选 0 / 本页 2 道')).toBeVisible()
  })

  it('clears selection when changing pages', async () => {
    seedTwoPages()
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.click(screen.getByRole('button', { name: '下一页' }))

    expect(await screen.findByText('第 21 道题')).toBeVisible()
    expect(screen.getByText('已选 0 / 本页 1 道')).toBeVisible()
    expect(screen.getByRole('checkbox', { name: '选择题目 10251' })).not.toBeChecked()
    expect(screen.getByRole('button', { name: '删除所选（0）' })).toBeDisabled()
  })

  it('clears selection when applying a new search', async () => {
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)
    await user.click(screen.getByRole('button', { name: '全选本页' }))
    await user.type(screen.getByLabelText('题干、知识与方法'), '第二道题')
    await user.click(screen.getByRole('button', { name: '搜索' }))

    await waitFor(() => expect(screen.queryByText(firstQuestion.stem_text)).not.toBeInTheDocument())
    expect(screen.getByText('已选 0 / 本页 1 道')).toBeVisible()
    expect(screen.getByRole('checkbox', { name: '选择题目 10232' })).not.toBeChecked()
  })

  it('requires confirmation and reports unique affected papers when deleting a batch', async () => {
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)
    await user.click(screen.getByRole('button', { name: '全选本页' }))
    await user.click(screen.getByRole('button', { name: '删除所选（2）' }))

    const dialog = screen.getByRole('dialog', { name: '删除所选题目？' })
    expect(dialog).toHaveTextContent('2 道题目')
    expect(dialog).toHaveTextContent('试卷')
    expect(dialog).toHaveTextContent('不可撤销')
    expect(deletedIds).toEqual([])
    await user.click(within(dialog).getByRole('button', { name: '返回' }))
    expect(deletedIds).toEqual([])
    await user.click(screen.getByRole('button', { name: '删除所选（2）' }))
    await user.click(screen.getByRole('button', { name: '确认删除' }))

    const outcome = await screen.findByRole('status', { name: '删除结果' })
    expect(outcome).toHaveTextContent('已删除 2 道题目')
    expect(outcome).toHaveTextContent('2 张试卷')
    expect(deletedIds).toEqual(['q-1', 'q-2'])
    expect(await screen.findByRole('heading', { name: '没有符合条件的题目' })).toBeVisible()
  })

  it('continues after a failed deletion and lists each failed question without removing it', async () => {
    server.use(
      http.delete(`${BASE}/questions/q-1`, () => HttpResponse.json({
        error: { code: 'RESOURCE_IN_USE', message: 'Question is referenced', request_id: 'blocked-delete' },
      }, { status: 409 })),
    )
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)
    await user.click(screen.getByRole('button', { name: '全选本页' }))
    await user.click(screen.getByRole('button', { name: '删除所选（2）' }))
    await user.click(screen.getByRole('button', { name: '确认删除' }))

    const outcome = await screen.findByRole('status', { name: '删除结果' })
    expect(outcome).toHaveTextContent('已删除 1 道题目')
    expect(outcome).toHaveTextContent('10231')
    expect(outcome).toHaveTextContent('该数据仍被其他内容引用，暂时不能删除。')
    expect(screen.getByText(firstQuestion.stem_text)).toBeVisible()
    expect(screen.queryByText(secondQuestion.stem_text)).not.toBeInTheDocument()
    expect(deletedIds).toEqual(['q-2'])
  })

  it('deletes only the selected question and does not apply an unsubmitted search draft', async () => {
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.type(screen.getByLabelText('题干、知识与方法'), '尚未提交的筛选')
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }))
    await user.click(screen.getByRole('button', { name: '确认删除题目' }))

    await screen.findByRole('status', { name: '删除结果' })
    expect(await screen.findByText(secondQuestion.stem_text)).toBeVisible()
    expect(screen.queryByText(firstQuestion.stem_text)).not.toBeInTheDocument()
    expect(screen.getByLabelText('题干、知识与方法')).toHaveValue('尚未提交的筛选')
    expect(deletedIds).toEqual(['q-1'])
  })

  it('retains single-question deletion outside multi-select mode', async () => {
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await user.click(await screen.findByRole('button', { name: '删除题目 10231' }))
    await user.click(screen.getByRole('button', { name: '确认删除题目' }))

    expect(await screen.findByRole('status', { name: '删除结果' })).toHaveTextContent('已删除 1 道题目')
    expect(screen.queryByText(firstQuestion.stem_text)).not.toBeInTheDocument()
    expect(screen.getByText(secondQuestion.stem_text)).toBeVisible()
    expect(deletedIds).toEqual(['q-1'])
  })

  it('returns to the last valid page when all questions on the last page are deleted', async () => {
    seedTwoPages()
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady()
    await user.click(screen.getByRole('button', { name: '下一页' }))
    await screen.findByText('第 21 道题')
    await enterSelection(user)
    await user.click(screen.getByRole('button', { name: '全选本页' }))
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }))
    await user.click(screen.getByRole('button', { name: '确认删除题目' }))

    expect(await screen.findByText('第 1 道题')).toBeVisible()
    expect(screen.queryByRole('navigation', { name: '分页' })).not.toBeInTheDocument()
    expect(screen.getAllByRole('checkbox')).toHaveLength(20)
    expect(screen.getByText('已选 0 / 本页 20 道')).toBeVisible()
    expect(deletedIds).toEqual(['q-21'])
  })

  it('locks selection, filters, and pagination while deletion is pending', async () => {
    seedTwoPages()
    const gate = Promise.withResolvers<void>()
    server.use(
      http.delete(`${BASE}/questions/q-1`, async () => {
        await gate.promise
        deletedIds.push('q-1')
        items = items.filter((item) => item.id !== 'q-1')
        return HttpResponse.json({ detached_papers: 2, paper_ids: ['paper-1', 'paper-2'] })
      }),
    )
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }))
    await user.click(screen.getByRole('button', { name: '确认删除题目' }))

    try {
      expect(screen.getByRole('checkbox', { name: '选择题目 10231' })).toBeDisabled()
      expect(screen.getByRole('button', { name: '退出多选' })).toBeDisabled()
      expect(screen.getByRole('button', { name: '全选本页' })).toBeDisabled()
      expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled()
      expect(screen.getByRole('button', { name: '搜索' })).toBeDisabled()
      expect(screen.getByLabelText('题干、知识与方法')).toBeDisabled()
    } finally {
      gate.resolve()
    }
    expect(await screen.findByRole('status', { name: '删除结果' })).toHaveTextContent('已删除 1 道题目')
  })

  it('returns to page 1 and clears the selection when the sort changes', async () => {
    const requests: URLSearchParams[] = []
    server.use(
      http.get(`${BASE}/questions`, ({ request }) => {
        const params = new URL(request.url).searchParams
        requests.push(params)
        const page = Number(params.get('page') || '1')
        return HttpResponse.json({
          items: items.slice((page - 1) * 20, page * 20),
          total: items.length,
          page,
          page_size: 20,
        })
      }),
    )
    seedTwoPages()
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await waitForListReady()

    await user.click(screen.getByRole('button', { name: '下一页' }))
    await screen.findByText('第 21 道题')
    await enterSelection(user)
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10251' }))
    expect(screen.getByText('已选 1 / 本页 1 道')).toBeVisible()

    // 排序字段按钮：切到名称默认升序。
    await user.click(screen.getByRole('button', { name: '题干排序' }))

    // 排序变化立即回到第 1 页并清空选择，不能只对当前页重排。
    await screen.findByText('第 1 道题')
    expect(requests[requests.length - 1].get('page')).toBe('1')
    expect(requests[requests.length - 1].get('sort_by')).toBe('name')
    expect(requests[requests.length - 1].get('sort_order')).toBe('asc')
    expect(screen.getByText('已选 0 / 本页 20 道')).toBeVisible()
    expect(screen.getByRole('checkbox', { name: '选择题目 10231' })).not.toBeChecked()
  })

  it('keeps the pending deletion and the selection when Escape is pressed', async () => {
    const gate = Promise.withResolvers<void>()
    server.use(
      http.delete(`${BASE}/questions/q-1`, async () => {
        await gate.promise
        deletedIds.push('q-1')
        items = items.filter((item) => item.id !== 'q-1')
        return HttpResponse.json({ detached_papers: 2, paper_ids: ['paper-1', 'paper-2'] })
      }),
    )
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }))
    await user.click(screen.getByRole('button', { name: '确认删除题目' }))

    try {
      const dialog = screen.getByRole('dialog', { name: '删除这道题目？' })
      await waitFor(() => expect(within(dialog).getByRole('button', { name: '删除中' })).toBeDisabled())
      // 进行中的删除不能被 Escape 取消，选择也不能被悬浮栏清空。
      fireEvent.keyDown(window, { key: 'Escape' })
      expect(screen.getByRole('dialog', { name: '删除这道题目？' })).toBeVisible()
      expect(screen.getByText('已选 1 / 本页 2 道')).toBeVisible()
      expect(within(dialog).getByRole('button', { name: '删除中' })).toBeDisabled()
      expect(within(dialog).getByRole('button', { name: '返回' })).toBeDisabled()
    } finally {
      gate.resolve()
    }
    expect(await screen.findByRole('status', { name: '删除结果' })).toHaveTextContent('已删除 1 道题目')
    expect(deletedIds).toEqual(['q-1'])
  })

  it('removes a successful deletion while a later selected question is still pending', async () => {
    const gate = Promise.withResolvers<void>()
    server.use(
      http.delete(`${BASE}/questions/q-2`, async () => {
        await gate.promise
        deletedIds.push('q-2')
        items = items.filter((item) => item.id !== 'q-2')
        return HttpResponse.json({ detached_papers: 2, paper_ids: ['paper-1', 'paper-2'] })
      }),
    )
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)
    await user.click(screen.getByRole('button', { name: '全选本页' }))
    await user.click(screen.getByRole('button', { name: '删除所选（2）' }))
    await user.click(screen.getByRole('button', { name: '确认删除' }))

    try {
      await waitFor(() => expect(screen.queryByRole('checkbox', { name: '选择题目 10231' })).not.toBeInTheDocument())
      expect(screen.getByRole('checkbox', { name: '选择题目 10232' })).toBeDisabled()
      expect(screen.getByText('已选 1 / 本页 1 道')).toBeVisible()
      expect(screen.getByRole('dialog', { name: '删除所选题目？' })).toHaveTextContent('2 道题目')
      expect(screen.queryByRole('status', { name: '删除结果' })).not.toBeInTheDocument()
    } finally {
      gate.resolve()
    }
    expect(await screen.findByRole('status', { name: '删除结果' })).toHaveTextContent('已删除 2 道题目')
    expect(deletedIds).toEqual(['q-1', 'q-2'])
  })

  it('does not restore successfully deleted cards when refreshing the list fails', async () => {
    server.use(
      http.get(`${BASE}/questions`, () => deletedIds.length
        ? HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'Refresh failed' } }, { status: 500 })
        : HttpResponse.json({ items, total: items.length, page: 1, page_size: 20 })),
    )
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await enterSelection(user)
    await user.click(screen.getByRole('checkbox', { name: '选择题目 10231' }))
    await user.click(screen.getByRole('button', { name: '删除所选（1）' }))
    await user.click(screen.getByRole('button', { name: '确认删除题目' }))

    expect(await screen.findByRole('alert')).toBeVisible()
    expect(screen.getByRole('status', { name: '删除结果' })).toHaveTextContent('已删除 1 道题目')
    expect(screen.queryByText(firstQuestion.stem_text)).not.toBeInTheDocument()
    expect(screen.getByText(secondQuestion.stem_text)).toBeVisible()
  })

  it('allows selection but hides all deletion controls from a regular user', async () => {
    const user = userEvent.setup()
    renderWithAuth(<QuestionLibrary />, testRegularUser)
    await enterSelection(user)
    await user.click(screen.getByRole('button', { name: '全选本页' }))

    expect(screen.getByText('已选 2 / 本页 2 道')).toBeVisible()
    expect(screen.queryByRole('button', { name: /删除/ })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '退出多选' }))
    expect(screen.queryByRole('button', { name: /删除/ })).not.toBeInTheDocument()
    expect(deletedIds).toEqual([])
  })
})
