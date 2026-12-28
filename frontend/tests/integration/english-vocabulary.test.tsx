import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, expect, it, vi } from 'vitest'

import { VocabularyLookup } from '@/features/english-vocabulary/VocabularyLookup'
import EnglishVocabularyPage from '@/app/english-vocabulary/page'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

beforeEach(() => { window.history.replaceState(null, '', '/english-vocabulary') })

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
  const { container } = render(<VocabularyLookup />)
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
  render(<VocabularyLookup />)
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

const counts = { paper_count: 2, question_count: 3, total_count: 7, tested_count: 2 }
const word = { ...counts, curriculum_level: 'primary', headword: 'go', derived_count: 1, members: ['go', 'going'] }
const collocation = {
  ...counts, collocation_key: 'accord to', display: 'according to', category: 'prep_phrase', gloss: '根据',
  verdict: 'rare' as const, grade_source: 'model' as const,
}

function rankingHandlers(health: { pending_question_count?: number, ungraded_collocation_count?: number, unclassified_question_count?: number } = {}) {
  const requests: URL[] = []
  server.use(
    http.get(base + '/summary', () => HttpResponse.json({
      paper_count: 168, question_count: 1456, analyzer_version: 6, versions: [6],
      years: [2025, 2024], categories: { prep_phrase: '介词短语' }, ...health,
    })),
    http.get(base + '/:resource', ({ request, params }) => {
      const url = new URL(request.url)
      requests.push(url)
      if (params.resource === 'unclassified') {
        const kind = url.searchParams.get('english_question_kind')
        return HttpResponse.json({
          items: [{
            question_id: 'uq1', question_number: 99, english_question_kind: kind || 'vocabulary_bank',
            stem_preview: 'Sample unclassified stem preview',
            sources: [{ paper_id: 'p1', paper_title: '异常模拟卷', region: '上海', exam_type: '一模', exam_year: 2025, question_no: '21', source_order: 1 }],
          }],
          total: kind === 'sentence_restoration' ? 4 : 12,
          page: Number(url.searchParams.get('page') || 1),
          page_size: Number(url.searchParams.get('page_size') || 20),
          by_kind: { vocabulary_bank: 8, sentence_restoration: 4 },
        })
      }
      if (params.resource === 'examples') return HttpResponse.json({
        items: [item], years: [2025], ...counts, occurrence_count: 7, context_count: 5, total: 1, page: 1, page_size: 20,
      })
      if (url.searchParams.get('format') === 'csv') return new HttpResponse('原形,词性\r\ngo,动词')
      const empty = url.searchParams.get('prefix') === 'zzz'
      const exclude = url.searchParams.get('exclude_level')
      const filteredWord = exclude === 'junior'
        ? { ...word, headword: 'astrophotometry', members: ['astrophotometry'], derived_count: 0, curriculum_level: 'unlisted' }
        : exclude === 'primary'
          ? { ...word, headword: 'research', members: ['research', 'researcher'], curriculum_level: 'junior' } : word
      return HttpResponse.json({
        items: empty ? [] : [params.resource === 'families' ? filteredWord : collocation],
        excluded_count: exclude === 'junior' ? 2496 : exclude === 'primary' ? 788 : 0,
        total: empty ? 0 : 32, page_size: Number(url.searchParams.get('page_size')), page: Number(url.searchParams.get('page')),
      })
    }),
  )
  return requests
}

it.each([
  [3, 5, '待分词 3 题 · 待分级搭配 5 条'],
  [3, 0, '待分词 3 题'],
  [0, 5, '待分级搭配 5 条'],
  [0, 0, ''],
] as const)('统计范围只提示待处理项目（%i 题、%i 条）', async (pending, ungraded, hint) => {
  rankingHandlers({ pending_question_count: pending, ungraded_collocation_count: ungraded })
  render(<EnglishVocabularyPage />)
  await screen.findByText('168')
  if (hint) expect(screen.getByText(`后台同步中 · ${hint}`)).toBeVisible()
  else expect(screen.queryByText(/后台同步中/)).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /未分类 .* 题 · 去排查/ })).not.toBeInTheDocument()
})

it('存在未分类题时展示入口并可切换筛选异常排查视图', async () => {
  const requests = rankingHandlers({ unclassified_question_count: 12 })
  const user = userEvent.setup()
  render(<EnglishVocabularyPage />)
  const entry = await screen.findByRole('button', { name: '未分类 12 题 · 去排查' })
  await user.click(entry)
  expect(await screen.findByText('Sample unclassified stem preview')).toBeVisible()
  expect(screen.getByRole('link', { name: '查看题目' })).toHaveAttribute('href', '/questions/uq1')
  await user.click(screen.getByRole('button', { name: '六选四（选句填空） · 4' }))
  await waitFor(() => expect(requests.at(-1)?.pathname).toBe('/api/v1/english-vocabulary/unclassified'))
  expect(requests.at(-1)?.searchParams.get('english_question_kind')).toBe('sentence_restoration')
})

it('固定搭配支持一键人工改判与恢复自动分级且不误触例句视图', async () => {
  let current: Omit<typeof collocation, 'verdict' | 'grade_source'> & { verdict: 'gaokao' | 'rare' | null; grade_source: 'model' | 'manual' | null } = { ...collocation }
  const calls: string[] = []
  server.use(
    http.get(base + '/summary', () => HttpResponse.json({
      paper_count: 168, question_count: 1456, analyzer_version: 13, versions: [13],
      years: [2025], categories: { prep_phrase: '介词短语' },
    })),
    http.get(base + '/collocations', () => HttpResponse.json({
      items: [current], total: 1, page: 1, page_size: 20,
    })),
    http.get(base + '/families', () => HttpResponse.json({
      items: [word], total: 1, page: 1, page_size: 20, excluded_count: 0,
    })),
    http.put(base + '/collocations/grade', async ({ request }) => {
      const body = await request.json() as { collocation_key: string; verdict: 'gaokao' | 'rare' }
      calls.push(`PUT:${body.collocation_key}:${body.verdict}`)
      current = { ...current, verdict: body.verdict, grade_source: 'manual' }
      return HttpResponse.json({ collocation_key: body.collocation_key, verdict: body.verdict, grade_source: 'manual' })
    }),
    http.delete(base + '/collocations/grade', ({ request }) => {
      const key = new URL(request.url).searchParams.get('collocation_key')
      calls.push(`DELETE:${key}`)
      current = { ...current, verdict: null, grade_source: null }
      return HttpResponse.json({ collocation_key: key, verdict: null, grade_source: null })
    }),
  )
  const user = userEvent.setup()
  render(<EnglishVocabularyPage />)
  await screen.findByText('go · going')
  await user.click(screen.getByRole('button', { name: '固定搭配' }))
  expect(await screen.findByText('生僻')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '将 according to 标为高考常见' }))
  await waitFor(() => expect(calls).toEqual(['PUT:accord to:gaokao']))
  expect(await screen.findByText('高考常见')).toBeVisible()
  expect(screen.getByText('人工')).toBeVisible()
  expect(screen.queryByRole('heading', { name: /according to/ })).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '恢复 according to 自动分级' }))
  await waitFor(() => expect(calls).toEqual(['PUT:accord to:gaokao', 'DELETE:accord to']))
  const row = screen.getByRole('row', { name: /according to/ })
  expect(await within(row).findByText('未分级')).toBeVisible()
})

it('单词榜支持行内调整课标等级与恢复默认', async () => {
  let currentLevel: 'unlisted' | 'senior_required' = 'unlisted'
  let currentSource: 'default' | 'manual' = 'default'
  const calls: string[] = []
  server.use(
    http.get(base + '/summary', () => HttpResponse.json({
      paper_count: 168, question_count: 1456, analyzer_version: 14, versions: [14],
      years: [2025], categories: { prep_phrase: '介词短语' },
    })),
    http.get(base + '/families', () => HttpResponse.json({
      items: [{
        ...counts, headword: 'physical', derived_count: 0, members: ['physical'],
        curriculum_level: currentLevel, curriculum_source: currentSource,
      }],
      total: 1, page: 1, page_size: 20, excluded_count: 0,
    })),
    http.put(base + '/curriculum-override', async ({ request }) => {
      const body = await request.json() as { lemma: string; curriculum_level: 'senior_required' }
      calls.push(`PUT:${body.lemma}:${body.curriculum_level}`)
      currentLevel = body.curriculum_level
      currentSource = 'manual'
      return HttpResponse.json({ ...body, curriculum_source: 'manual' })
    }),
    http.delete(base + '/curriculum-override', ({ request }) => {
      const lemma = new URL(request.url).searchParams.get('lemma')
      calls.push(`DELETE:${lemma}`)
      currentLevel = 'unlisted'
      currentSource = 'default'
      return HttpResponse.json({ lemma, curriculum_level: 'unlisted', curriculum_source: 'default' })
    }),
  )
  const user = userEvent.setup()
  render(<EnglishVocabularyPage />)
  expect(await screen.findByRole('cell', { name: '未收录' })).toBeVisible()
  await user.click(screen.getByRole('button', { name: '调整 physical 课标等级' }))
  await user.selectOptions(screen.getByLabelText('选择 physical 课标等级'), 'senior_required')
  await waitFor(() => expect(calls).toEqual(['PUT:physical:senior_required']))
  expect(await screen.findByText(/高中必修/)).toBeVisible()
  expect(screen.getByText('人工')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '恢复 physical 默认等级' }))
  await waitFor(() => expect(calls).toEqual(['PUT:physical:senior_required', 'DELETE:physical']))
  expect(await screen.findByRole('cell', { name: '未收录' })).toBeVisible()
})

it('默认按卷数展示词族，详情链接只携带统计范围', async () => {
  const requests = rankingHandlers()
  const user = userEvent.setup()
  render(<EnglishVocabularyPage />)
  expect(await screen.findByText('go · going')).toBeVisible()
  expect(await screen.findByText('168')).toBeVisible()
  expect(screen.queryByText(/后台同步中/)).not.toBeInTheDocument()
  expect(screen.getByText('汉译英、作文不计入')).toBeVisible()
  expect(requests[0].searchParams.get('sort_by')).toBe('papers')
  await user.selectOptions(screen.getByLabelText('词性'), 'VERB')
  await user.selectOptions(screen.getByLabelText('起始年份'), '2024')
  await user.selectOptions(screen.getByLabelText('结束年份'), '2025')
  await user.selectOptions(screen.getByLabelText('英语题型'), 'cloze')
  await user.click(await screen.findByRole('button', { name: '考查次数' }))
  await user.click(screen.getByLabelText('只看考查位置'))
  await user.click(await screen.findByRole('button', { name: '下一页' }))
  await screen.findByText('21')
  expect(Object.fromEntries(requests.at(-1)!.searchParams)).toMatchObject({
    pos: 'VERB', year_from: '2024', year_to: '2025', english_question_kind: 'cloze', tested_only: 'true', sort_by: 'tested', page: '2',
  })
  expect(requests[0].pathname).toBe('/api/v1/english-vocabulary/families')
  expect(screen.getByRole('link', { name: 'go' })).toHaveAttribute('href',
    '/english-vocabulary/words/go?year_from=2024&year_to=2025&english_question_kind=cloze&tested_only=true')
  expect(screen.getByText('派生词数')).toBeVisible()
  await user.type(screen.getByLabelText('前缀搜索'), 'zzz')
  expect(await screen.findByText('当前筛选条件下没有词条。')).toBeVisible()
  expect(requests.at(-1)!.searchParams.get('page')).toBe('1')
})

it('搭配默认全部，按类别与分级导出，展示写法点击后按键查例句', async () => {
  const requests = rankingHandlers()
  const user = userEvent.setup()
  render(<EnglishVocabularyPage />)
  await screen.findByText('go · going')
  await user.click(screen.getByRole('button', { name: '固定搭配' }))
  expect(await screen.findByText('根据')).toBeVisible()
  expect(requests.at(-1)!.searchParams.get('include')).toBe('all')
  await user.selectOptions(screen.getByLabelText('搭配类别'), 'prep_phrase')
  await user.selectOptions(screen.getByLabelText('搭配分级'), 'rare')
  await screen.findByText('根据')
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:dictionary')
  try {
    await user.click(screen.getByRole('button', { name: '导出 CSV' }))
    await waitFor(() => expect(click).toHaveBeenCalled())
    expect(Object.fromEntries(requests.at(-1)!.searchParams)).toMatchObject({
      format: 'csv', include: 'rare', category: 'prep_phrase',
    })
  } finally {
    click.mockRestore()
    create.mockRestore()
  }
  await user.click(screen.getByRole('button', { name: /查看 according to 介词短语/ }))
  await screen.findByRole('link', { name: /查看题目/ })
  expect(requests.at(-1)!.searchParams.get('collocation_key')).toBe('accord to')
})

it('仅单词按课标排除并同步导出，切换搭配不带单词筛选', async () => {
  const requests = rankingHandlers()
  const user = userEvent.setup()
  render(<EnglishVocabularyPage />)
  expect(await screen.findByRole('cell', { name: '小学' })).toBeVisible()
  expect(screen.getByText(/排除基础词汇按成员判断/)).toBeVisible()
  const filter = screen.getByLabelText('排除基础词汇')
  expect(filter).toHaveValue('none')
  await user.click(screen.getByRole('button', { name: '下一页' }))
  await screen.findByText('21')
  await user.selectOptions(filter, 'primary')
  expect(await screen.findByText(/已整族排除 788 个/)).toBeVisible()
  expect(requests.at(-1)!.searchParams.get('page')).toBe('1')
  expect(screen.getByRole('cell', { name: '初中' })).toBeVisible()
  await user.selectOptions(filter, 'junior')
  expect(await screen.findByText(/已整族排除 2,496 个/)).toBeVisible()
  expect(screen.queryByText(/research · researcher/)).not.toBeInTheDocument()
  expect(screen.getByRole('cell', { name: '未收录' })).toBeVisible()
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:words')
  try {
    await user.click(screen.getByRole('button', { name: '导出 CSV' }))
    await waitFor(() => expect(click).toHaveBeenCalled())
    expect(requests.at(-1)!.pathname).toBe('/api/v1/english-vocabulary/families')
    expect(Object.fromEntries(requests.at(-1)!.searchParams)).toMatchObject({ format: 'csv', exclude_level: 'junior' })
  } finally {
    click.mockRestore()
    create.mockRestore()
  }
  await user.click(screen.getByRole('button', { name: '固定搭配' }))
  await screen.findByText('根据')
  expect(requests.at(-1)!.searchParams.has('exclude_level')).toBe(false)
  expect(screen.queryByLabelText('排除基础词汇')).not.toBeInTheDocument()
  expect(screen.queryByText('课标等级')).not.toBeInTheDocument()
  expect(screen.queryByText(/已整族排除/)).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '单词' }))
  await screen.findByText(/已整族排除 2,496 个/)
  await user.click(screen.getByRole('button', { name: '重置筛选' }))
  expect(await screen.findByRole('cell', { name: '小学' })).toBeVisible()
  expect(screen.getByLabelText('排除基础词汇')).toHaveValue('none')
})

it('词头被排除时展示主代表词和原族，链接带排除档位，改等级针对所示单词', async () => {
  const calls: string[] = []
  server.use(
    http.get(base + '/summary', () => HttpResponse.json({
      paper_count: 168, question_count: 1456, analyzer_version: 15, versions: [15], years: [2025], categories: {},
    })),
    http.get(base + '/families', ({ request }) => {
      const excluding = new URL(request.url).searchParams.get('exclude_level') === 'junior'
      const family = { ...counts, headword: 'sure', derived_count: 1, members: excluding ? ['ensure'] : ['sure', 'ensure'] }
      return HttpResponse.json({
        items: [excluding ? { ...family, curriculum_level: 'senior_required', representative: 'ensure' } : { ...family, curriculum_level: 'primary', representative: null }],
        total: 1, page: 1, page_size: 20, excluded_count: 0,
      })
    }),
    http.put(base + '/curriculum-override', async ({ request }) => {
      const body = await request.json() as { lemma: string; curriculum_level: string }
      calls.push(`${body.lemma}:${body.curriculum_level}`)
      return HttpResponse.json({ ...body, curriculum_source: 'manual' })
    }),
  )
  const user = userEvent.setup()
  render(<EnglishVocabularyPage />)
  expect(await screen.findByRole('link', { name: 'sure' })).toHaveAttribute('href', '/english-vocabulary/words/sure')
  await user.selectOptions(screen.getByLabelText('排除基础词汇'), 'junior')
  expect(await screen.findByRole('link', { name: 'ensure（sure 族）' }))
    .toHaveAttribute('href', '/english-vocabulary/words/sure?exclude_level=junior')
  expect(screen.getByRole('cell', { name: '高中必修' })).toBeVisible()
  await user.click(screen.getByRole('button', { name: '调整 ensure 课标等级' }))
  await user.selectOptions(screen.getByLabelText('选择 ensure 课标等级'), 'senior_elective')
  await waitFor(() => expect(calls).toEqual(['ensure:senior_elective']))
})

it('词族和搭配表头切换方向，校验区间、页码及每页条数，刷新保留排序', async () => {
  const requests = rankingHandlers()
  const user = userEvent.setup()
  const view = render(<EnglishVocabularyPage />)
  expect(await screen.findByText('2 / 168（1.2%）')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '词头' }))
  expect(await screen.findByRole('columnheader', { name: '词头' })).toHaveAttribute('aria-sort', 'ascending')
  await user.click(screen.getByRole('button', { name: '词头' }))
  expect(await screen.findByRole('columnheader', { name: '词头' })).toHaveAttribute('aria-sort', 'descending')
  await user.click(screen.getByRole('button', { name: '末页' }))
  await screen.findByText('21')
  const jump = screen.getByLabelText('跳转页码')
  await user.type(jump, '3')
  expect(jump).toBeInvalid()
  await user.clear(jump)
  await user.type(jump, '1{Enter}')
  expect(await screen.findByRole('button', { name: '首页' })).toBeDisabled()
  await user.selectOptions(screen.getByLabelText('每页条数'), '50')
  await screen.findByText('go · going')
  expect(requests.at(-1)!.searchParams.get('page_size')).toBe('50')
  await user.type(screen.getByLabelText('总次数最小值'), '101')
  await user.type(screen.getByLabelText('总次数最大值'), '99')
  expect(await screen.findByRole('alert')).toHaveTextContent('最小值不能超过最大值')
  await user.clear(screen.getByLabelText('总次数最大值'))
  await user.click(screen.getByRole('button', { name: '固定搭配' }))
  await user.click(await screen.findByRole('button', { name: '题数' }))
  await screen.findByText('根据')
  expect(Object.fromEntries(requests.at(-1)!.searchParams)).toMatchObject({
    min_occurrences: '101', sort_by: 'questions', sort_dir: 'desc',
  })
  view.unmount()
  render(<EnglishVocabularyPage />)
  expect(await screen.findByRole('columnheader', { name: '题数' })).toHaveAttribute('aria-sort', 'descending')
  expect(screen.getByText('根据')).toBeVisible()
})
