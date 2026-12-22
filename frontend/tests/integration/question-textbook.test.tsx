import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useState } from 'react'
import QuestionsPage from '@/app/questions/page'
import { QuestionLibrary } from '@/features/questions/QuestionLibrary'
import { TextbookPanel } from '@/features/questions/TextbookPanel'
import type { QuestionDto, TextbookCatalog, TextbookDecision, TextbookView } from '@/lib/api'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const API = 'http://localhost:3000/api/v1'
const ELLIPSE = 'selective-1:2.2'
const VECTOR = 'required-2:8.2'
const catalog: TextbookCatalog = {
  catalog_version: 'sh-hs-math-v1',
  nodes: [
    { id: 'selective-1', parent_id: null, type: 'volume', title: '选择性必修第一册', sort_order: 1, printed_page: null },
    { id: 'selective-1:2', parent_id: 'selective-1', type: 'chapter', title: '圆锥曲线', sort_order: 2, printed_page: 35 },
    { id: ELLIPSE, parent_id: 'selective-1:2', type: 'section', title: '椭圆', sort_order: 3, printed_page: 45 },
    { id: 'required-2', parent_id: null, type: 'volume', title: '必修第二册', sort_order: 4, printed_page: null },
    { id: 'required-2:8', parent_id: 'required-2', type: 'chapter', title: '向量', sort_order: 5, printed_page: 85 },
    { id: VECTOR, parent_id: 'required-2:8', type: 'section', title: '向量的数量积', sort_order: 6, printed_page: 105 },
  ],
}
const view: TextbookView = {
  catalog_version: catalog.catalog_version, revision: 1, state: 'linked', source: 'ai', reason: null,
  links: [{ node_id: ELLIPSE, scope_key: '1', role: 'primary', evidence: '由焦点求方程',
    display_path: ['选择性必修第一册', '圆锥曲线', '椭圆'], printed_page: 45 }],
}
const q: QuestionDto = {
  id: 'q-x', question_number: 8, question_type: 'subjective', stem_text: '椭圆综合题',
  quality_status: 'active', subject: 'math', stage: null, grade: null, difficulty_score: null,
  difficulty_label: null, paper_count: 0, version: 3, created_at: '2026-12-16T00:00:00Z',
  updated_at: '2026-12-16T00:00:00Z', textbook: view,
}

function stubQuestions() {
  const queries: URLSearchParams[] = []
  server.use(http.get(`${API}/questions`, ({ request }) => {
    const params = new URL(request.url).searchParams
    queries.push(params)
    return HttpResponse.json({
      items: [q], total: 21, page: Number(params.get('page')), page_size: 20,
      ...(params.has('include_textbook_counts') ? {
        textbook_counts: { [ELLIPSE]: 1, 'selective-1:2': 2, 'selective-1': 17, 'required-2': 6 },
      } : {}),
    })
  }))
  return queries
}

describe('沪教版教材章节关联', () => {
  afterEach(() => vi.unstubAllGlobals())
  beforeEach(() => {
    window.history.replaceState({}, '', '/questions')
    server.use(http.get(`${API}/textbooks/sh-hs-math`, () => HttpResponse.json(catalog)))
  })

  it('默认展示 AI 关联，状态冲突保留草稿和原版本', async () => {
    let payload: TextbookDecision | null = null
    server.use(http.put(`${API}/questions/q-x/textbook`, async ({ request }) => {
      payload = await request.json() as TextbookDecision
      return HttpResponse.json({ detail: '题目或教材关联已更新' }, { status: 409 })
    }))
    const user = userEvent.setup()
    render(<TextbookPanel question={q} onRefresh={async () => {}} onSaved={() => { throw new Error('不应保存') }} />)
    expect(screen.getByText('AI 关联')).toBeInTheDocument()
    expect(screen.getByText('· 第 45 页')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '编辑教材关联' }))
    await screen.findByRole('option', { name: '必修第二册 · 8.2 向量的数量积' })
    const field = screen.getByRole('textbox', { name: '关联 1 证据' })
    await user.clear(field)
    await user.type(field, '待保存证据')
    await user.click(screen.getByRole('button', { name: '保存关联' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('草稿已保留')
    expect(field).toHaveValue('待保存证据')
    expect(payload).toMatchObject({ version: 3, revision: 1, action: 'replace', links: [{ evidence: '待保存证据' }] })
  })

  it('遇到冲突可比较最新版本，不静默覆盖、不丢失草稿，主动保存后立即显示', async () => {
    const requests: TextbookDecision[] = []
    const latest = { ...view, revision: 2, links: [{ ...view.links[0], evidence: '另一人保存的判断' }] }
    server.use(http.put(`${API}/questions/q-x/textbook`, async ({ request }) => {
      const body = await request.json() as TextbookDecision
      requests.push(body)
      if (body.revision === 1) {
        return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: '版本不符' } }, { status: 409 })
      }
      return HttpResponse.json({ ...view, source: 'manual', revision: 3, links: [{ ...view.links[0], ...body.links?.[0] }] })
    }))
    function Editable() {
      const [question, setQuestion] = useState(q)
      return <TextbookPanel question={question}
        onRefresh={async () => setQuestion({ ...q, version: 4, textbook: latest })}
        onSaved={(textbook) => setQuestion({ ...question, textbook })} />
    }
    const user = userEvent.setup()
    render(<Editable />)
    await user.click(screen.getByRole('button', { name: '编辑教材关联' }))
    await screen.findByRole('option', { name: /椭圆/ })
    const field = screen.getByRole('textbox', { name: '关联 1 证据' })
    await user.clear(field)
    await user.type(field, '自己的判断')
    const save = screen.getByRole('button', { name: '保存关联' })
    await user.click(save)
    await user.click(await screen.findByRole('button', { name: '刷新题目并比较' }))
    expect(await screen.findByText('另一人保存的判断')).toBeVisible()
    expect(field).toHaveValue('自己的判断')
    expect(save).toBeDisabled()
    await user.click(screen.getByRole('button', { name: /保留草稿并基于最新版本/ }))
    expect(requests).toHaveLength(1)
    await user.click(save)
    expect(await screen.findByText('人工关联')).toBeInTheDocument()
    expect(screen.getByText('自己的判断')).toBeVisible()
    expect(requests[1]).toMatchObject({ revision: 2, version: 4, links: [{ evidence: '自己的判断' }] })
  })

  it('展示前置与辅助并带角色范围跳转，限制重复章节和同问多个主考', async () => {
    const user = userEvent.setup()
    const alt = { ...view.links[0], node_id: VECTOR, role: 'supporting' as const, display_path: ['必修第二册', '向量', '向量的数量积'] }
    const third = { ...alt, role: 'prerequisite' as const, scope_key: '2' }
    render(<TextbookPanel question={{ ...q, textbook: { ...view, links: [alt, third, ...view.links] } }}
      onRefresh={async () => {}} onSaved={() => {}} />)
    const links = screen.getAllByRole('link')
    expect(links[0]).toHaveTextContent('椭圆')
    expect(links[1].getAttribute('href')).toContain('textbook_scope=supporting')
    expect(links[2].getAttribute('href')).toContain('textbook_scope=all')
    await user.click(screen.getByRole('button', { name: '编辑教材关联' }))
    await screen.findAllByRole('option', { name: /椭圆/ })
    await user.selectOptions(screen.getByRole('combobox', { name: '关联 2 角色' }), 'primary')
    await user.selectOptions(screen.getByRole('combobox', { name: '关联 1 角色' }), 'primary')
    expect(screen.getByText(/且仅需一个主考/)).toBeInTheDocument()
    await user.selectOptions(screen.getByRole('combobox', { name: '关联 1 教材章节' }), ELLIPSE)
    expect(screen.getByText(/不能重复关联/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '保存关联' })).toBeDisabled()
  })

  it('重复 URL 节点恢复并按多个章节筛选，应用时回第一页，返回链接保留条件', async () => {
    window.history.replaceState({}, '', `/questions?textbook_node=${encodeURIComponent(ELLIPSE)}&textbook_scope=supporting&page=2`)
    const queries = stubQuestions()
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await screen.findByText('椭圆综合题')
    expect(queries[0].getAll('textbook_node')).toEqual([ELLIPSE])
    expect(queries[0].get('page')).toBe('2')
    expect(queries[0].has('include_textbook_counts')).toBe(false)
    await user.click(screen.getByRole('button', { name: /沪教版教材章节/ }))
    await screen.findByRole('checkbox', { name: /必修第二册/ })
    await waitFor(() => expect(queries.at(-1)?.get('include_textbook_counts')).toBe('true'))
    await user.click(screen.getByRole('checkbox', { name: /^必修第二册/ }))
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(new URLSearchParams(window.location.search).getAll('textbook_node')).toEqual([ELLIPSE, 'required-2']))
    expect(queries.at(-1)?.get('page')).toBe('1')
    expect(queries.at(-1)?.get('textbook_scope')).toBe('supporting')
    expect(queries.at(-1)?.has('textbook_node[]')).toBe(false)
    expect(screen.getAllByText('椭圆综合题')).toHaveLength(1)
    const detail = screen.getByRole('link', { name: /查看详情/ })
    const url = new URL(detail.getAttribute('href')!, window.location.origin)
    expect(new URLSearchParams(url.searchParams.get('bank') ?? '').getAll('textbook_node')).toEqual([ELLIPSE, 'required-2'])
  })

  it('首屏恢复重复 URL 键并展开选中项，按题型、地区和年份取交集，计数直接使用服务端去重数字', async () => {
    const queries = stubQuestions()
    const user = userEvent.setup()
    render(await QuestionsPage({ searchParams: Promise.resolve({
      textbook_node: [ELLIPSE, VECTOR, VECTOR], textbook_scope: 'all', page: '3',
      region: '上海', exam_year: '2025', school: '南洋', question_type: 'subjective',
    }) }))
    await screen.findByText('椭圆综合题')
    expect(queries[0].getAll('textbook_node')).toEqual([ELLIPSE, VECTOR])
    expect(screen.getByRole('button', { name: '上海（全部）' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: /^2025$/ })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByPlaceholderText('请输入学校名称')).toHaveValue('南洋')
    await user.click(screen.getByRole('button', { name: /沪教版教材章节/ }))
    expect(await screen.findByRole('checkbox', { name: /选择性必修第一册.*17/ })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: /椭圆.*1/ })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /向量的数量积/ })).toBeChecked()
    expect(screen.getByLabelText('教材关联范围')).toHaveValue('all')
    await user.click(screen.getByRole('checkbox', { name: /第 2 章 圆锥曲线/ }))
    await user.click(screen.getByRole('button', { name: /^2026$/ }))
    await waitFor(() => expect(queries.at(-1)?.get('exam_year')).toBe('2026'))
    const params = queries.at(-1)!
    expect(params.get('region')).toBe('上海')
    expect(params.get('question_type')).toBe('subjective')
    expect(params.get('school')).toBe('南洋')
    expect(params.get('page')).toBe('1')
    expect(params.getAll('textbook_node')).toEqual([ELLIPSE, VECTOR, 'selective-1:2'])
    const href = screen.getByRole('link', { name: /查看详情/ }).getAttribute('href')!
    const back = new URLSearchParams(new URL(href, location.origin).searchParams.get('bank')!)
    expect(back.get('exam_year')).toBe('2026')
    expect(back.get('region')).toBe('上海')
    expect(back.get('school')).toBe('南洋')
    expect(back.getAll('textbook_node')).toEqual(params.getAll('textbook_node'))
  })

  it.each(['unlinked', 'skipped'])('切换为 %s 状态时同时清除章节和角色范围，收起后不请求计数', async (state) => {
    const queries = stubQuestions()
    const user = userEvent.setup()
    render(<QuestionLibrary initialQuery={`textbook_node=${ELLIPSE}&textbook_scope=all`} />)
    await screen.findByText('椭圆综合题')
    const trigger = screen.getByRole('button', { name: /沪教版教材章节/ })
    await user.click(trigger)
    const leaf = await screen.findByRole('checkbox', { name: /椭圆/ })
    expect(leaf).toBeChecked()
    await user.selectOptions(screen.getByLabelText('教材状态'), state)
    expect(screen.getByRole('checkbox', { name: /选择性必修第一册/ })).toBeDisabled()
    expect(screen.getByLabelText('教材关联范围')).toBeDisabled()
    await user.keyboard('{Escape}')
    expect(trigger).toHaveFocus()
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await waitFor(() => expect(queries.at(-1)?.get('textbook_state')).toBe(state))
    expect(queries.at(-1)?.has('textbook_node')).toBe(false)
    expect(queries.at(-1)?.has('textbook_scope')).toBe(false)
    expect(queries.at(-1)?.has('include_textbook_counts')).toBe(false)
    await user.click(screen.getByRole('button', { name: '重置筛选' }))
    await waitFor(() => expect(queries.at(-1)?.has('textbook_state')).toBe(false))
  })

  it('反复打开收起目录不触发付费语义查询，只有主动搜索才更新节点题数', async () => {
    const queries = stubQuestions()
    const user = userEvent.setup()
    render(<QuestionLibrary initialQuery="search_mode=semantic&q=ellipse" />)
    const trigger = screen.getByRole('button', { name: /沪教版教材章节/ })
    expect(trigger).toBeDisabled()
    await screen.findByText('椭圆综合题')
    await user.click(trigger)
    await screen.findByRole('checkbox', { name: /选择性必修第一册/ })
    expect(screen.getByText(/点击搜索更新题数/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '收起目录' }))
    await user.click(trigger)
    expect(queries).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: '搜索' }))
    await screen.findByRole('checkbox', { name: /选择性必修第一册.*17/ })
    await user.click(trigger)
    await user.click(trigger)
    expect(queries).toHaveLength(2)
    expect(queries[1].get('include_textbook_counts')).toBe('true')
  })

  it('手机语义搜索可从抽屉显式更新题数，再次展开不重复调用', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
    const queries = stubQuestions()
    const user = userEvent.setup()
    render(<QuestionLibrary initialQuery="search_mode=semantic&q=ellipse" />)
    await screen.findByText('椭圆综合题')
    const trigger = screen.getByRole('button', { name: /沪教版教材章节/ })
    await user.click(trigger)
    await screen.findByRole('checkbox', { name: /选择性必修第一册/ })
    expect(queries).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: '搜索并更新题数' }))
    await waitFor(() => expect(trigger).toBeEnabled())
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(queries[1].get('include_textbook_counts')).toBe('true')
    expect(queries[1].get('search_mode')).toBe('semantic')
    await user.click(trigger)
    expect(await screen.findByRole('checkbox', { name: /选择性必修第一册.*17/ })).toBeVisible()
    expect(queries).toHaveLength(2)
  })

  it('手机目录以原生抽屉打开，按 Esc 返回触发器，也可以直接应用跨册筛选', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
    const queries = stubQuestions()
    const user = userEvent.setup()
    render(<QuestionLibrary />)
    await screen.findByText('椭圆综合题')
    const trigger = screen.getByRole('button', { name: /沪教版教材章节/ })
    await user.click(trigger)
    expect(await screen.findByRole('dialog', { name: /教材章节筛选/ })).toBeVisible()
    await user.click(await screen.findByRole('checkbox', { name: /必修第二册/ }))
    await user.keyboard('{Escape}')
    expect(trigger).toHaveFocus()
    expect(document.body.style.overflow).not.toBe('hidden')
    await user.click(trigger)
    await user.click(screen.getByRole('button', { name: '展开 选择性必修第一册' }))
    await user.click(screen.getByRole('button', { name: '展开 第 2 章 圆锥曲线' }))
    await user.click(screen.getByRole('checkbox', { name: /椭圆/ }))
    await user.click(screen.getByRole('button', { name: '应用筛选' }))
    await waitFor(() => expect(queries.at(-1)?.getAll('textbook_node')).toEqual(['required-2', ELLIPSE]))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
  })
})
