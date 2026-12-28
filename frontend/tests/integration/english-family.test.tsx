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
      searchParams: Promise.resolve({ year_from: '2024', tested_only: 'true', english_question_kind: 'cloze', exclude_level: 'junior' }) }))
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
    expect(Object.fromEntries(requests[0].searchParams)).toMatchObject({ year_from: '2024', tested_only: 'true', english_question_kind: 'cloze', exclude_level: 'junior' })
    await user.selectOptions(screen.getByLabelText('起始年份'), '2025')
    await user.selectOptions(await screen.findByLabelText('搭配类别'), 'verb_prep')
    for (const [button, table] of [['导出词族成员 CSV', 'members'], ['导出固定搭配 CSV', 'collocations']]) {
      await user.click(await screen.findByRole('button', { name: button }))
      await waitFor(() => expect(Object.fromEntries(requests.at(-1)!.searchParams)).toMatchObject({ export: table, year_from: '2025', category: 'verb_prep', exclude_level: 'junior' }))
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

it('词族详情支持调整课标等级、拆为独立词族、改归词族与恢复默认并展示错误', async () => {
  const user = userEvent.setup()
  const calls: string[] = []
  const counts = { paper_count: 2, question_count: 3, total_count: 4, tested_count: 1 }
  let headLevel = 'unlisted'
  let headSource: 'default' | 'manual' = 'default'
  let memberSource: 'default' | 'manual' = 'default'
  server.use(
    http.get(base + '/summary', () => HttpResponse.json({ years: [2025], categories: { verb_prep: '动词+介词' } })),
    http.get(base + '/families/depend', () => HttpResponse.json({
      ...counts, paper_total: 8, years: { 2025: 2 }, headword: 'depend',
      curriculum_level: headLevel, curriculum_source: headSource,
      members: [
        { ...counts, lemma: 'depend', pos: 'VERB', derived_from: null, evidence: [], curriculum_level: headLevel, curriculum_source: headSource, family_source: 'default', surface_forms: ['depend'] },
        { ...counts, lemma: 'dependent', pos: 'ADJ', derived_from: 'depend', evidence: ['人工归属'], curriculum_level: 'junior', curriculum_source: 'default', family_source: memberSource, surface_forms: ['dependent'] },
      ],
      collocations: [],
    })),
    http.put(base + '/curriculum-override', async ({ request }) => {
      const body = await request.json() as { lemma: string; curriculum_level: string }
      calls.push(`CURR_PUT:${body.lemma}:${body.curriculum_level}`)
      headLevel = body.curriculum_level
      headSource = 'manual'
      return HttpResponse.json({ ...body, curriculum_source: 'manual' })
    }),
    http.delete(base + '/curriculum-override', ({ request }) => {
      const lemma = new URL(request.url).searchParams.get('lemma')
      calls.push(`CURR_DEL:${lemma}`)
      headLevel = 'unlisted'
      headSource = 'default'
      return HttpResponse.json({ lemma, curriculum_level: 'unlisted', curriculum_source: 'default' })
    }),
    http.put(base + '/families/override', async ({ request }) => {
      const body = await request.json() as { lemma: string; headword: string }
      if (body.headword === 'nested') {
        return HttpResponse.json({ error: { message: '目标词头 nested 当前归属于词族 root' } }, { status: 422 })
      }
      calls.push(`FAM_PUT:${body.lemma}:${body.headword}`)
      memberSource = 'manual'
      return HttpResponse.json({ ...body, family_source: 'manual' })
    }),
    http.delete(base + '/families/override', ({ request }) => {
      const lemma = new URL(request.url).searchParams.get('lemma')
      calls.push(`FAM_DEL:${lemma}`)
      memberSource = 'default'
      return HttpResponse.json({ lemma, headword: 'depend', family_source: 'default' })
    }),
  )
  render(await WordFamilyPage({ params: Promise.resolve({ headword: 'depend' }), searchParams: Promise.resolve({}) }))
  const select = await screen.findByLabelText('调整词头课标等级')
  await user.selectOptions(select, 'senior_required')
  await waitFor(() => expect(calls).toContain('CURR_PUT:depend:senior_required'))
  await user.click(await screen.findByRole('button', { name: '恢复默认等级' }))
  await waitFor(() => expect(calls).toContain('CURR_DEL:depend'))
  await user.click(screen.getByRole('button', { name: '将 dependent 拆为独立词族' }))
  await waitFor(() => expect(calls).toContain('FAM_PUT:dependent:dependent'))
  await user.click(await screen.findByRole('button', { name: '恢复 dependent 默认归属' }))
  await waitFor(() => expect(calls).toContain('FAM_DEL:dependent'))
  await user.click(screen.getByRole('button', { name: '改归 dependent 词族' }))
  await user.type(screen.getByLabelText('将 dependent 改归目标词头'), 'nested')
  await user.click(screen.getByRole('button', { name: '确认' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('目标词头 nested 当前归属于词族 root')
  expect(screen.queryByRole('combobox', { name: '单词或固定搭配' })).not.toBeInTheDocument()
})

it('排除档位下置灰被剔除成员，标注随词族等级，可切回整族', async () => {
  const user = userEvent.setup()
  const requests: URL[] = []
  const counts = { paper_count: 2, question_count: 3, total_count: 4, tested_count: 1 }
  server.use(
    http.get(base + '/summary', () => HttpResponse.json({ years: [2025], categories: {} })),
    http.get(base + '/families/sure', ({ request }) => {
      const url = new URL(request.url)
      requests.push(url)
      const excluding = url.searchParams.get('exclude_level') === 'junior'
      return HttpResponse.json({
        ...counts, paper_total: 8, years: { 2025: 2 }, headword: 'sure', curriculum_level: 'primary', collocations: [],
        members: [
          { ...counts, lemma: 'sure', pos: 'ADJ', derived_from: null, evidence: [], curriculum_level: 'primary', excluded: excluding, surface_forms: ['sure'] },
          { ...counts, lemma: 'ensure', pos: 'VERB', derived_from: 'sure', evidence: [], curriculum_level: 'senior_required', excluded: false, surface_forms: ['ensure'] },
          { ...counts, lemma: 'surely', pos: 'ADV', derived_from: 'sure', evidence: [], curriculum_level: 'primary', curriculum_source: 'inherited', excluded: excluding, surface_forms: ['surely'] },
        ],
      })
    }),
  )
  render(await WordFamilyPage({ params: Promise.resolve({ headword: 'sure' }), searchParams: Promise.resolve({ exclude_level: 'junior' }) }))
  expect(await screen.findByText(/只计未排除的成员/)).toBeVisible()
  const [members] = screen.getAllByRole('table').map(el => within(el))
  const row = (name: string) => members.getByRole('button', { name: new RegExp('查看 ' + name + ' ') }).closest('tr')!
  expect(row('sure')).toHaveTextContent('不计入')
  expect(row('ensure')).not.toHaveTextContent('不计入')
  expect(row('surely')).toHaveTextContent('随词族')
  await user.selectOptions(screen.getByLabelText('排除基础词汇'), 'none')
  await waitFor(() => expect(requests.at(-1)!.searchParams.get('exclude_level')).toBe('none'))
  await waitFor(() => expect(screen.queryByText('不计入')).not.toBeInTheDocument())
})

it('原卷错拼成员默认折叠，展开后显示订正写法且频次照计', async () => {
  const user = userEvent.setup()
  const counts = { paper_count: 1, question_count: 1, total_count: 2, tested_count: 0 }
  server.use(
    http.get(base + '/summary', () => HttpResponse.json({ years: [2025], categories: {} })),
    http.get(base + '/families/fit', () => HttpResponse.json({
      ...counts, paper_total: 8, years: { 2025: 1 }, headword: 'fit', curriculum_level: 'junior', collocations: [],
      members: [
        { ...counts, lemma: 'fit', pos: 'VERB', derived_from: null, evidence: [], curriculum_level: 'junior', surface_forms: ['fit'] },
        { ...counts, lemma: 'ftting', pos: 'NOUN', derived_from: 'fit', evidence: [], curriculum_level: 'junior', surface_forms: ['ftting'],
          misspelling: { correct_form: 'fitting', reason: 'OCR错误', source: '审计清单' } },
      ],
    })),
  )
  render(await WordFamilyPage({ params: Promise.resolve({ headword: 'fit' }), searchParams: Promise.resolve({}) }))
  const toggle = await screen.findByRole('button', { name: '展开原卷错拼 · 1 条 · 共 2 次' })
  expect(screen.getByRole('heading', { name: '词族成员 · 2' })).toBeVisible()
  expect(screen.queryByRole('button', { name: /查看 ftting/ })).not.toBeInTheDocument()
  await user.click(toggle)
  expect(screen.getByRole('button', { name: /查看 ftting/ })).toBeVisible()
  expect(screen.getByText('应为 fitting')).toBeVisible()
  expect(screen.getByRole('button', { name: /收起原卷错拼/ })).toHaveAttribute('aria-expanded', 'true')
})
