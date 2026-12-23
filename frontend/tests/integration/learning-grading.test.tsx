import { fireEvent, render, screen, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { expect, it, vi } from 'vitest'

import { GradingReportSection } from '@/features/learning/GradingReportSection'
import { GradingReviewPanel } from '@/features/learning/GradingReviewPanel'
import { SheetPageButton, SheetPreviewProvider } from '@/features/learning/SheetPreview'
import { api } from '@/lib/api/client'
import type { GradeItem, GradingRun } from '@/lib/api/learningGrading'
import { server } from '../msw/server'

const correct: GradeItem = {
  key: null, number: '1', stem: '计算一加一', kind: 'fill_blank', answer: '2', reference: '2',
  reference_source: 'paper', knowledge_source: 'paper', full_score: 4, score: 4, status: 'correct',
  diagnosis: '计算正确', advice: '继续练习', knowledge: ['加法'], page: 1, source: 'rule',
  knowledge_ids: [], error_cause: null, pitfall_ids: [], pitfalls: [],
}
const wrong: GradeItem = {
  ...correct, number: '2', stem: '计算七加五', answer: '13', reference: '12',
  score: 0, status: 'incorrect', diagnosis: '进位错误', page: 2,
}
const run: GradingRun = {
  id: 'sheet', version: 1, status: 'ready', paper_id: null, paper_title: null, exam_id: null,
  exam_name: null, created_at: '2026-12-10T00:00:00Z', error: null, page_count: 2,
  work_kind: null, work_date: null, work_title: null, published_at: null, return_note: null,
  items: [correct, wrong, { ...wrong, number: '3', score: null, source: 'review', status: 'uncertain' }],
}
const button = (name: string | RegExp) => screen.getByRole('button', { name })
const card = (n: number) => screen.getByRole('article', { name: `第 ${n} 题` })

it('筛选后跳转待核题会显示目标卡片，切回原题保留未保存的人工给分', () => {
  const original = HTMLElement.prototype.scrollIntoView
  HTMLElement.prototype.scrollIntoView = vi.fn()
  try {
    render(<GradingReviewPanel studentId="a" run={run} busyGlobal={false}
      onRunUpdated={vi.fn()} onConfirmed={vi.fn()} onRequestDiscard={vi.fn()}
      onDirtyChange={vi.fn()} onBusyChange={vi.fn()} onViewExamReport={vi.fn()} />)
    const nav = within(screen.getByRole('navigation', { name: '题号导航' }))
    const score = () => within(card(2)).getByLabelText(/人工给分/)
    fireEvent.change(score(), { target: { value: '1.5' } })
    fireEvent.click(button(/^错题\/失分/))
    expect(screen.queryByRole('article', { name: '第 3 题' })).toBeNull()
    fireEvent.click(nav.getByRole('button', { name: /下一待核/ }))
    expect(card(3)).toHaveFocus()
    fireEvent.click(button(/^待核对 \(/))
    expect(screen.queryByRole('article', { name: '第 2 题' })).toBeNull()
    fireEvent.click(nav.getByRole('button', { name: /第 2 题.*已改未存/ }))
    expect(card(2)).toHaveFocus()
    expect(score()).toHaveValue('1.5')
    expect(button('确认并写入学情')).toBeDisabled()
  } finally {
    HTMLElement.prototype.scrollIntoView = original
  }
})

it('按题页预览、翻页和退出，仅在同一批改中复用已验证页图，手填卷无原件入口', async () => {
  const adapter = api.defaults.adapter
  const requests: unknown[] = []
  const file = new File(['pdf'], 'sheet.pdf', { type: 'application/pdf' })
  api.defaults.adapter = async config => {
    requests.push([config.url, config.data])
    return { data: ['data:image/jpeg;base64,YQ==', 'data:image/jpeg;base64,Yg=='], config,
      status: 200, statusText: 'OK', headers: {} }
  }
  try {
    const preview = (current: GradingRun, original: File | null) => (
      <SheetPreviewProvider key={current.id} studentId="a" run={current} file={original}>
        <SheetPageButton page={2} />
      </SheetPreviewProvider>
    )
    const { rerender } = render(preview(run, file))
    expect(requests).toHaveLength(0)
    fireEvent.click(button('查看原卷'))
    expect(await screen.findByAltText(/原件第 2 页/)).toHaveAttribute('src', 'data:image/jpeg;base64,Yg==')
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'ArrowLeft' })
    expect(screen.getByAltText(/原件第 1 页/)).toBeVisible()
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    rerender(preview({ ...run, version: 2 }, file))
    fireEvent.click(button('查看原卷'))
    expect(screen.getByAltText(/原件第 2 页/)).toBeVisible()
    rerender(preview({ ...run, id: 'other' }, null))
    fireEvent.click(button('查看原卷'))
    expect(button('选择原件并预览')).toBeEnabled()
    expect(screen.queryByRole('img')).toBeNull()
    expect(requests).toEqual([['/learning/students/a/gradings/sheet/preview', file]])
    rerender(preview({ ...run, id: 'manual', page_count: 0 }, null))
    expect(screen.queryByRole('button', { name: '查看原卷' })).toBeNull()
  } finally {
    api.defaults.adapter = adapter
  }
})

it('报告按知识点定位错题，筛选失分时保留所有题卡供打印', async () => {
  const confirmed = { ...run, status: 'confirmed', items: [correct, wrong] }
  server.use(http.get('http://localhost:3000/api/v1/learning/students/a/gradings/sheet',
    () => HttpResponse.json(confirmed)))
  render(<GradingReportSection studentId="a" gradingId="sheet" onLoaded={vi.fn()} />)
  const summary = await screen.findByRole('region', { name: '失分分析' })
  expect(summary).toHaveTextContent('整卷失分 4 分')
  const fullCredit = card(1)
  fireEvent.click(button(/^只看失分题/))
  expect(fullCredit).toBeInTheDocument()
  expect(fullCredit).not.toBeVisible()
  // 全局 [hidden] 在打印模式仍强制隐藏，筛选只能使用可被打印样式覆盖的展示属性。
  expect(fullCredit).not.toHaveAttribute('hidden')
  fireEvent.click(within(summary).getByRole('button', { name: '第 2 题' }))
  expect(card(2)).toHaveFocus()
  fireEvent.click(button(/^显示全部/))
  expect(fullCredit).toBeVisible()
})

it('超过五个失分知识点时保留其余节点供打印，可在屏幕上展开', async () => {
  const items = Array.from({ length: 6 }, (_, i) => ({
    ...wrong, number: String(i + 1), knowledge: ['考点' + (i + 1)],
  }))
  server.use(http.get('http://localhost:3000/api/v1/learning/students/a/gradings/sheet',
    () => HttpResponse.json({ ...run, status: 'confirmed', items })))
  render(<GradingReportSection studentId="a" gradingId="sheet" onLoaded={vi.fn()} />)
  const summary = within(await screen.findByRole('region', { name: '失分分析' }))
  const last = summary.getByText('考点6')
  expect(last).not.toBeVisible()
  expect(last.closest('li')).not.toHaveAttribute('hidden')
  fireEvent.click(summary.getByRole('button', { name: /展开全部/ }))
  expect(last).toBeVisible()
})

it('逐题卡片显示错因与易错点，历史结果显示未分类，可在编辑区改选错因', () => {
  const caused: GradeItem = { ...wrong, error_cause: 'calculation', pitfall_ids: ['hs.pitfalls.sign'], pitfalls: ['符号错误'] }
  const history: GradeItem = { ...wrong, number: '3' }
  render(<GradingReviewPanel studentId="a" run={{ ...run, items: [correct, caused, history] }} busyGlobal={false}
    onRunUpdated={vi.fn()} onConfirmed={vi.fn()} onRequestDiscard={vi.fn()}
    onDirtyChange={vi.fn()} onBusyChange={vi.fn()} onViewExamReport={vi.fn()} />)
  const second = within(card(2))
  const causes = within(second.getByLabelText('错因与易错点'))
  expect(causes.getByText('计算失误')).toBeVisible()
  expect(causes.getByText('易错点 · 符号错误')).toBeVisible()
  expect(within(card(3)).getByText('未分类')).toBeVisible()
  expect(within(card(1)).queryByText('未分类')).toBeNull()
  const select = second.getByLabelText(/错因（判为错或部分对时必选）/)
  expect(select).toHaveValue('calculation')
  fireEvent.change(select, { target: { value: 'reading' } })
  expect(select).toHaveValue('reading')
})
