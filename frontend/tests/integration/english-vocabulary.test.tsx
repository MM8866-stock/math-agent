import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { expect, it } from 'vitest'

import EnglishVocabularyPage from '@/app/english-vocabulary/page'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const base = 'http://localhost:3000/api/v1/english-vocabulary'
const term = { key: 'go', display: 'go', pos: 'VERB', kind: 'word', exact: true, question_count: 2 }
const item = {
  question_id: 'q1', question_number: 42, english_question_kind: 'reading_comprehension',
  reading_passage: 'B', text: '😀 Go, go!', sentence_index: 0,
  hits: [2, 6].map(start => ({ char_start: start, char_end: start + 2, segment_role: 'passage', position: 'context' })),
  sources: [{ paper_id: 'p1', paper_title: '模拟卷', region: '上海', exam_type: '一模', exam_year: 2025, question_no: '22', source_order: 2 }],
}

it('反查词形，按码点高亮并保留原卷链接，翻页后筛选回到第一页', async () => {
  const queries: URLSearchParams[] = []
  server.use(
    http.get(base + '/suggestions', () => HttpResponse.json([term])),
    http.get(base + '/examples', ({ request }) => {
      const params = new URL(request.url).searchParams
      queries.push(params)
      const empty = params.has('position')
      return HttpResponse.json({
        items: empty ? [] : [item], total: empty ? 0 : 2, page: Number(params.get('page')), page_size: 1,
        years: [2025], paper_count: 1, question_count: 2, occurrence_count: 3, tested_count: 0, context_count: 3,
      })
    }),
  )
  const user = userEvent.setup()
  const { container } = render(<EnglishVocabularyPage />)
  await user.type(screen.getByRole('combobox', { name: '单词或固定搭配' }), 'went')
  await screen.findByRole('option', { name: /go 动词/ })
  await user.keyboard('{ArrowDown}{Enter}')
  const link = await screen.findByRole('link', { name: /上海.*一模.*模拟卷.*22/ })
  expect(link).toHaveAttribute('href', '/questions/q1?fromPaper=p1&sourceOrder=2')
  expect(queries[0].get('lemma')).toBe('go')
  expect(queries[0].get('pos')).toBe('VERB')
  expect(Array.from(container.querySelectorAll('mark'), mark => mark.textContent)).toEqual(['Go', 'go'])
  expect(container.querySelector('p[lang=en]')).toHaveTextContent('😀 Go, go!')
  await user.click(screen.getByRole('button', { name: '下一页' }))
  await waitFor(() => expect(queries.at(-1)?.get('page')).toBe('2'))
  await user.selectOptions(screen.getByLabelText('位置'), 'tested')
  expect(await screen.findByText(/当前筛选条件下没有例句/)).toBeVisible()
  expect(queries.at(-1)?.get('page')).toBe('1')
  expect(queries.at(-1)?.get('position')).toBe('tested')
})

it('同形多词性须选择，搭配按键查询，无结果时显示提示', async () => {
  let query: URLSearchParams | undefined
  server.use(
    http.get(base + '/suggestions', ({ request }) => {
      const q = new URL(request.url).searchParams.get('q')
      return HttpResponse.json(q === 'go' ? [term, { ...term, pos: 'NOUN' }] : q === 'years ago'
        ? [{ ...term, kind: 'collocation', key: 'year ago', display: 'years ago', pos: null }] : [])
    }),
    http.get(base + '/examples', ({ request }) => {
      query = new URL(request.url).searchParams
      return HttpResponse.json({ items: [], years: [], total: 0, page: 1, page_size: 20 })
    }),
  )
  render(<EnglishVocabularyPage />)
  const user = userEvent.setup()
  const input = screen.getByLabelText('单词或固定搭配')
  await user.type(input, 'go{Enter}')
  expect(await screen.findByText('请选择词条与词性')).toBeVisible()
  expect(query).toBeUndefined()
  await user.clear(input)
  await user.type(input, 'zxxx{Enter}')
  expect(await screen.findByText('未找到匹配词条')).toBeVisible()
  await user.clear(input)
  await user.type(input, 'years ago{Enter}')
  await waitFor(() => expect(query?.get('collocation_key')).toBe('year ago'))
  expect(query?.has('lemma')).toBe(false)
})
