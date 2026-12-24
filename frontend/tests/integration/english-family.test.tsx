import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { expect, it, vi } from 'vitest'

import WordFamilyPage from '@/app/english-vocabulary/words/[headword]/page'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const base = 'http://localhost:3000/api/v1/english-vocabulary'

it('词族详情继承筛选，按成员词性和搭配键查例句，导出跟随范围和类别', async () => {
  const user = userEvent.setup()
  const requests: URL[] = []
  const counts = { paper_count: 2, question_count: 3, total_count: 4, tested_count: 1 }
  server.use(
    http.get(base + '/summary', () => HttpResponse.json({ years: [2024, 2025], categories: { verb_prep: '动词+介词' } })),
    http.get(base + '/families/depend', ({ request }) => {
      const url = new URL(request.url)
      requests.push(url)
      if (url.searchParams.has('export')) return new HttpResponse('csv')
      return HttpResponse.json({
        ...counts, paper_total: 8, years: { 2025: 2 }, headword: 'depend', curriculum_level: 'junior',
        members: [{ ...counts, lemma: 'dependent', pos: 'ADJ', derived_from: 'depend', evidence: ['wordnet: derivation (-ent)'], curriculum_level: 'junior', surface_forms: ['dependent'] },
          { ...counts, lemma: 'depend', pos: 'VERB', evidence: [], curriculum_level: 'junior', surface_forms: ['depend'], paper_count: 1, total_count: 10 }],
        collocations: [{ ...counts, collocation_key: 'depend on', display: 'depend on', category: 'verb_prep', gloss: '依靠' },
          { ...counts, collocation_key: 'be dependent on', display: 'be dependent on', category: 'verb_prep', gloss: '取决于', paper_count: 1 }],
      })
    }),
    http.get(base + '/examples', ({ request }) => {
      requests.push(new URL(request.url))
      return HttpResponse.json({ ...counts, years: [], total: 0, items: [], occurrence_count: 0, context_count: 0 })
    }),
  )
  const scroll = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:family')
  try {
    render(await WordFamilyPage({ params: Promise.resolve({ headword: 'depend' }),
      searchParams: Promise.resolve({ year_from: '2024', tested_only: 'true', english_question_kind: 'cloze' }) }))
    expect(await screen.findByText('wordnet: derivation (-ent)')).toBeVisible()
    expect(screen.getAllByText('2 / 8（25.0%）')).toHaveLength(3)
    const [members, phrases] = screen.getAllByRole('table').map(el => within(el))
    expect(members.getAllByRole('row')[1]).toHaveTextContent('dependent')
    await user.click(members.getByRole('button', { name: '总次数' }))
    expect(members.getAllByRole('row')[1]).toHaveTextContent('动词')
    await user.click(phrases.getByRole('button', { name: '展示写法' }))
    expect(phrases.getAllByRole('row')[1]).toHaveTextContent('be dependent on')
    expect(members.getByRole('columnheader', { name: '总次数' })).toHaveAttribute('aria-sort', 'descending')
    await user.click(members.getByRole('button', { name: '总次数' }))
    expect(members.getAllByRole('row')[1]).toHaveTextContent('形容词')
    expect(requests).toHaveLength(1)
    expect(Object.fromEntries(requests[0].searchParams)).toMatchObject({ year_from: '2024', tested_only: 'true', english_question_kind: 'cloze' })
    await user.selectOptions(screen.getByLabelText('起始年份'), '2025')
    await user.selectOptions(await screen.findByLabelText('搭配类别'), 'verb_prep')
    for (const [button, table] of [['导出词族成员 CSV', 'members'], ['导出固定搭配 CSV', 'collocations']]) {
      await user.click(await screen.findByRole('button', { name: button }))
      await waitFor(() => expect(Object.fromEntries(requests.at(-1)!.searchParams)).toMatchObject({ export: table, year_from: '2025', category: 'verb_prep' }))
    }
    await user.click(screen.getByRole('button', { name: /查看 dependent 形容词/ }))
    await waitFor(() => expect(Object.fromEntries(requests.at(-1)!.searchParams)).toMatchObject({ lemma: 'dependent', pos: 'ADJ' }))
    await user.click(screen.getByRole('button', { name: /返回 depend 词族/ }))
    await user.click(screen.getByRole('button', { name: /查看 depend on 动词/ }))
    await waitFor(() => expect(requests.at(-1)!.searchParams.get('collocation_key')).toBe('depend on'))
  } finally {
    scroll.mockRestore()
    click.mockRestore()
    create.mockRestore()
  }
})
