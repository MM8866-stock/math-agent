// 模块职责：单题详情导入 AI 解析（pilot_solution）的默认展示、来源限定、回退与状态一致性验收。
// 验收依据：共享任务 task-27。只经 MSW 替身观察请求与界面契约，不调用模型、不启停服务。

import { screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import QuestionPage from '@/app/questions/[questionId]/page'
import { QuestionDetail } from '@/features/questions/QuestionDetail'
import type { PaperPilotSolution, QuestionDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const HASH = 'a'.repeat(64)
const PAPER_ID = '3f1c2a54-9b6e-4d7a-8c21-5e0f9a7b1d33'
const OTHER_PAPER_ID = '7c9d1e02-4b3a-4f58-9d61-2a8e5c0f7b44'
const EMPTY_PAPER_ID = '00000000-0000-4000-8000-000000000000'
const PILOT_PENDING = '已有导入 AI 解析；题库暂无正式生成任务，打开页面不会触发模型调用。'
const NO_PILOT_PENDING = '暂无 AI 解答'
const dimension = {
  review_status: 'none',
  applicability: 'none',
  current_assessment: null,
  current_source: null,
  legacy: false,
  calibration_status: null,
  stale: false,
  latest_suggestion: null,
  latest_decision: null,
}

function pilot(overrides: Partial<PaperPilotSolution> = {}): PaperPilotSolution {
  return {
    n: 1,
    batch: '第一批',
    version: 3,
    answer: '试评答案 B',
    entry: '先配方再比较',
    steps: ['步骤一：配方', '步骤二：比较'],
    verification: '代入检验',
    pitfall: '忽略定义域',
    recheck: '复算通过',
    knowledge: [{ name: '二次函数', note: '顶点式', role: 'core' }],
    methods: [{ name: '配方法', note: '化顶点式' }],
    difficulty: [
      {
        key: 'concept',
        name: '概念理解',
        level: 'L2',
        score: 4,
        max_score: 8,
        note: '依据步骤一',
        evidence_ref: 'step:1',
      },
    ],
    score: 50,
    correction: null,
    review_owner: null,
    review_reasons: [],
    options_json: { A: '1', B: '2' },
    answer_text: 'A',
    solution_text: '解析正文',
    figures: [],
    ...overrides,
  }
}

function question(overrides: Partial<QuestionDto> = {}): QuestionDto {
  return {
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
    version: 3,
    created_at: '2026-07-12T00:00:00Z',
    updated_at: '2026-07-12T00:00:00Z',
    options_json: { A: '1', B: '2' },
    answer_text: 'A',
    solution_text: '解析正文',
    formulas: null,
    figures: null,
    content_fingerprint: 'a'.repeat(64),
    knowledge_points: [],
    ...overrides,
  }
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/questions/:questionId`, () => HttpResponse.json(question())),
    http.get(`${BASE}/questions/:questionId/papers`, () => HttpResponse.json({ items: [] })),
    http.get(`${BASE}/questions/:questionId/duplicate-candidates`, () =>
      HttpResponse.json({ items: [] }),
    ),
    http.get(`${BASE}/questions/:questionId/metadata`, () =>
      HttpResponse.json({
        question_id: 'q-1',
        version: 3,
        has_metadata: false,
        legacy: false,
        dimensions: { knowledge: dimension, difficulty: dimension },
        latest_run: null,
        assessment_history: [],
        decision_history: [],
      }),
    ),
    http.get(`${BASE}/questions/:questionId/processing`, () =>
      HttpResponse.json({
        question_id: 'q-1',
        version: 3,
        input_hash: HASH,
        status: 'pending',
        index_status: 'unavailable',
        index_error: null,
        settings_url: '/settings/models',
        run: null,
      }),
    ),
    http.get(`${BASE}/questions/:questionId/solution-sources`, () =>
      HttpResponse.json({ has_zjw_annotated_source: false, items: [] }),
    ),
  )
})

function observeDetailRequests() {
  const detail: string[] = []
  const all: string[] = []
  const observe = ({ request }: { request: Request }) => {
    const url = new URL(request.url)
    all.push(`${request.method} ${url.pathname}${url.search}`)
    if (url.pathname.endsWith('/questions/q-1')) detail.push(url.search)
  }
  server.events.on('request:start', observe)
  return { detail, all, stop: () => server.events.removeListener('request:start', observe) }
}

describe('单题详情导入 AI 解析', () => {
  it('默认展示有效导入 AI 解析，保留原文对照，pending 文案不与已有解析矛盾', async () => {
    const user = userEvent.setup()
    const { all, stop } = observeDetailRequests()
    try {
      server.use(
        http.get(`${BASE}/questions/:questionId`, () =>
          HttpResponse.json(
            question({
              pilot_solution: pilot(),
              content_provenance: {
                answer: { source: 'original', content_hash: HASH },
                solution: { source: 'original', content_hash: HASH },
              },
            }),
          ),
        ),
      )
      render(<QuestionDetail questionId="q-1" />)

      const region = await screen.findByRole('region', { name: '导入 AI 解析' })
      expect(within(region).getByText('试评答案 B')).toBeVisible()
      expect(within(region).getByText('先配方再比较')).toBeVisible()
      expect(within(region).getByText('步骤一：配方')).toBeVisible()
      expect(within(region).queryByText(/批内序号/)).toBeNull()
      // 导入 AI 解析只读展示，不重复原文答案与解析文本。
      expect(within(region).queryByText('解析正文')).toBeNull()
      expect(screen.getByRole('button', { name: 'AI 解答' })).toHaveAttribute(
        'aria-pressed',
        'true',
      )
      expect(screen.getByRole('button', { name: /原卷解析|题库解析/ })).toHaveAttribute(
        'aria-pressed',
        'false',
      )
      expect(screen.queryByText(PILOT_PENDING)).toBeNull()
      expect(screen.queryByText(NO_PILOT_PENDING)).toBeNull()
      expect(all.some((entry) => entry.startsWith('POST'))).toBe(false)
      expect(all.some((entry) => entry.includes('/solution-sources'))).toBe(false)

      await user.click(screen.getByRole('button', { name: /原卷解析|题库解析/ }))
      const original = await screen.findByRole('region', { name: '原解析（原文识别）' })
      expect(original).toHaveTextContent('解析正文')
      expect(original).toHaveTextContent('A')
      expect(screen.queryByRole('region', { name: '导入 AI 解析' })).toBeNull()
      await waitFor(() =>
        expect(all.filter((entry) => entry.includes('/solution-sources'))).toHaveLength(1),
      )
    } finally {
      stop()
    }
  })

  it('同时保留历史 AI 结果，历史分组不承载导入 AI 解析文本', async () => {
    server.use(
      http.get(`${BASE}/questions/:questionId`, () =>
        HttpResponse.json(
          question({
            pilot_solution: pilot(),
            content_provenance: {
              answer: { source: 'ai_generated', content_hash: HASH },
              solution: { source: 'ai_generated', content_hash: HASH },
            },
          }),
        ),
      ),
    )
    render(<QuestionDetail questionId="q-1" />)

    expect(await screen.findByRole('region', { name: '导入 AI 解析' })).toBeVisible()
    const historical = await screen.findByRole('region', { name: '历史 AI 解答' })
    expect(historical).toHaveTextContent('解析正文')
    expect(within(historical).queryByText('试评答案 B')).toBeNull()
  })

  it('缺少导入 AI 解析时回退为未生成状态，默认展开 AI 视图', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${BASE}/questions/:questionId`, () =>
        HttpResponse.json(question({ pilot_solution: null })),
      ),
    )
    render(<QuestionDetail questionId="q-1" />)

    await screen.findByRole('heading', { name: '题目详情' })
    expect(screen.getByRole('button', { name: 'AI 解答' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(screen.getByRole('button', { name: /原卷解析|题库解析/ })).toHaveAttribute(
      'aria-pressed',
      'false',
    )
    expect(screen.queryByRole('region', { name: '导入 AI 解析' })).toBeNull()

    await user.click(screen.getByRole('button', { name: 'AI 解答' }))
    expect(await screen.findByText(NO_PILOT_PENDING)).toBeVisible()
    expect(screen.queryByText(PILOT_PENDING)).toBeNull()
    expect(screen.queryByRole('region', { name: '导入 AI 解析' })).toBeNull()
  })

  it('来源参数精确传给详情请求，非法来源不扩大匹配也不展示试评解析', async () => {
    const { detail, stop } = observeDetailRequests()
    server.use(
      http.get(`${BASE}/questions/:questionId`, ({ request }) => {
        const url = new URL(request.url)
        const scoped =
          url.searchParams.get('paper_id') === PAPER_ID &&
          url.searchParams.get('source_order') === '2'
        return HttpResponse.json(
          question({ pilot_solution: pilot({ answer: scoped ? 'A 卷答案' : '未限定来源答案' }) }),
        )
      }),
    )
    try {
      const scopedCases: Array<{ search: Record<string, string>; query: string }> = [
        {
          search: { fromPaper: PAPER_ID, sourceOrder: '2' },
          query: `?paper_id=${PAPER_ID}&source_order=2`,
        },
        { search: { fromPaper: PAPER_ID }, query: `?paper_id=${PAPER_ID}` },
        { search: {}, query: '' },
      ]
      for (const item of scopedCases) {
        detail.length = 0
        const view = render(
          await QuestionPage({
            params: Promise.resolve({ questionId: 'q-1' }),
            searchParams: Promise.resolve(item.search),
          }),
        )
        expect(await screen.findByRole('region', { name: '导入 AI 解析' })).toBeVisible()
        await waitFor(() => expect(detail.length).toBeGreaterThan(0))
        expect(detail.every((search) => search === item.query)).toBe(true)
        view.unmount()
      }

      const invalidCases: Array<Record<string, string>> = [
        { fromPaper: 'paper-1' },
        { fromPaper: PAPER_ID, sourceOrder: '0' },
        { fromPaper: PAPER_ID, sourceOrder: '2.5' },
        { fromPaper: PAPER_ID, sourceOrder: 'abc' },
        { sourceOrder: '2' },
        { fromPaper: '' },
      ]
      for (const search of invalidCases) {
        detail.length = 0
        const view = render(
          await QuestionPage({
            params: Promise.resolve({ questionId: 'q-1' }),
            searchParams: Promise.resolve(search),
          }),
        )
        await screen.findByRole('heading', { name: '题目详情' })
        await waitFor(() => expect(detail.length).toBeGreaterThan(0))
        expect(detail.every((value) => value === '')).toBe(true)
        await waitFor(() =>
          expect(screen.queryByRole('region', { name: '导入 AI 解析' })).toBeNull(),
        )
        view.unmount()
      }
    } finally {
      stop()
    }
  })

  it('切换来源卷时卸载旧试评解析，来源没有解析时回退为未生成', async () => {
    server.use(
      http.get(`${BASE}/questions/:questionId`, ({ request }) => {
        const paperId = new URL(request.url).searchParams.get('paper_id')
        if (paperId === EMPTY_PAPER_ID) {
          return HttpResponse.json(question({ pilot_solution: null }))
        }
        const answer = paperId === OTHER_PAPER_ID ? 'B 卷答案' : 'A 卷答案'
        return HttpResponse.json(question({ pilot_solution: pilot({ answer }) }))
      }),
    )
    const view = render(<QuestionDetail questionId="q-1" fromPaperId={PAPER_ID} />)
    expect(await screen.findByText('A 卷答案')).toBeVisible()

    view.rerender(<QuestionDetail questionId="q-1" fromPaperId={OTHER_PAPER_ID} />)
    expect(await screen.findByText('B 卷答案')).toBeVisible()
    await waitFor(() => expect(screen.queryByText('A 卷答案')).toBeNull())

    view.rerender(<QuestionDetail questionId="q-1" fromPaperId={EMPTY_PAPER_ID} />)
    await waitFor(() => expect(screen.queryByText('B 卷答案')).toBeNull())
    expect(screen.queryByRole('region', { name: '导入 AI 解析' })).toBeNull()
  })

  it('展示修订解析、待核对提示与知识点，不展示旧难度与二次复核，重复点睛时隐藏', async () => {
    server.use(
      http.get(`${BASE}/questions/:questionId`, () =>
        HttpResponse.json(
          question({
            pilot_solution: pilot({
              entry: '步骤一：配方',
              correction: {
                title: '订正参考答案',
                problem: '原解析漏解',
                fix: '补全另一支',
                explanation: '按定义域筛选',
                verification: '回代成立',
              },
              review_owner: '目录缺项',
              review_reasons: ['知识点未匹配'],
            }),
          }),
        ),
      ),
    )
    render(<QuestionDetail questionId="q-1" />)

    const region = await screen.findByRole('region', { name: '导入 AI 解析' })
    expect(within(region).getByText('修订解析')).toBeVisible()
    expect(within(region).getByText('仅知识点映射待补，不属于原题问题。')).toBeVisible()
    expect(within(region).getByRole('region', { name: '修订解析' })).toHaveTextContent(
      '补全另一支',
    )
    expect(within(region).getByText('代入检验')).toBeVisible()
    expect(within(region).queryByText('思路点睛')).not.toBeInTheDocument()
    expect(within(region).queryByText('估计难度 50 / 100')).not.toBeInTheDocument()
    expect(within(region).queryByText(/八维难度/)).not.toBeInTheDocument()
    expect(within(region).queryByText('概念理解')).not.toBeInTheDocument()
    expect(within(region).queryByText(/二次复核/)).not.toBeInTheDocument()
    expect(within(region).queryByText('复算通过')).not.toBeInTheDocument()
    expect(within(screen.getByRole('complementary', { name: '知识与难度' })).getByText('二次函数')).toBeInTheDocument()
  })
})
