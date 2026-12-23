import { fireEvent, render, screen } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { expect, it } from 'vitest'

import { StudentWorkSummary } from '@/features/learning/StudentWorkSummary'
import { server } from '../msw/server'

it('按时间范围读取学生端统计，显示全对率、错因与薄弱知识点', async () => {
  const ranges: (string | null)[] = []
  server.use(http.get('http://localhost:3000/api/v1/learning/students/s/summary', ({ request }) => {
    const range = new URL(request.url).searchParams.get('range')
    ranges.push(range)
    return HttpResponse.json(range === 'all' ? {
      range, works: 3, judged: 8, correct: 6, partial: 1, incorrect: 0, blank: 1,
      causes: { method: 1 }, weak: [{ id: 'hs.func.mono', name: '函数单调性', chapter: { id: 'hs.func', name: '函数' }, wrong: 2, total: 4 }],
    } : { range, works: 0, judged: 0, correct: 0, partial: 0, incorrect: 0, blank: 0, causes: {}, weak: [] })
  }))
  render(<StudentWorkSummary studentId="s" />)
  expect(await screen.findByText('这段时间还没有发布给学生的批改结果。')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '全部' }))
  expect(await screen.findByText('75%')).toBeVisible()
  expect(screen.getByText('思路方法')).toBeVisible()
  expect(screen.getByText('未作答')).toBeVisible()
  expect(screen.getByText('函数单调性')).toBeVisible()
  expect(screen.getByText('错 2 / 4')).toBeVisible()
  expect(ranges).toEqual(['30d', 'all'])
})
