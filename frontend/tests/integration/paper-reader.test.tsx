// 模块职责：前端自动化测试（frontend/tests/integration/paper-reader.test.tsx）。
// 覆盖 /papers/[paperId] 逐题阅读（嵌入 QuestionDetail）：默认页签与整卷浏览兼容、卷内前后/目录/键盘导航、公式区横向滚动、
// 快速切题的响应隔离、真实题干选项与教材加载（不额外调 getQuestionPapers）、原解析原图按需加载与对照、
// 卡片来源与知识点不跨卡，以及内联生成确认、预览保存与三维难度/旧试评回退。

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import PaperPage from '@/app/papers/[paperId]/page'
import type { ReaderRow } from '@/features/papers/PaperReaderTypes'
import { PaperReader } from '@/features/papers/PaperReader'
import type {
  MetadataDimensionView,
  MetadataRunDto,
  PaperPilotSolution,
  PaperQuestionDto,
  ProcessingFeatureCardDto,
  ProcessingSolutionCardDto,
  QuestionDto,
  QuestionMetadataDto,
  QuestionProcessingDto,
} from '@/lib/api'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const PAPER_ID = '11111111-1111-1111-1111-111111111111'
const PAPER_TITLE = '2026年徐汇期末'

const paper = {
  id: PAPER_ID,
  paper_title: PAPER_TITLE,
  source_provider: 'zjw',
  source_title: '组卷网页面标题',
  original_filename: 'source-file.pdf',
  subject: 'math',
  stage: 'high_school',
  grade: 'grade_10',
  semester: null,
  exam_year: 2026,
  region: '徐汇',
  exam_type: '期末',
  source_citation: '2026年徐汇期末',
  question_count: 2,
  current_result_job_id: 'job-current',
  version: 3,
  created_at: '2026-07-12T00:00:00Z',
  updated_at: '2026-07-12T00:00:00Z',
}

/** 试卷内的一道题次（卷内顺序即 source_order）。 */
function row(order: number, overrides: Partial<PaperQuestionDto> = {}): PaperQuestionDto {
  return {
    question_id: `q-${order}`,
    question_number: order,
    source_order: order,
    question_no: String(order),
    has_zjw_annotated_source: false,
    solution_source_id: null,
    question_type: 'subjective',
    stem_text: `第 ${order} 题题干`,
    quality_status: 'active',
    candidate_id: null,
    candidate_status: null,
    duplicate_of_question_id: null,
    ...overrides,
  }
}

function question(id: string, overrides: Partial<QuestionDto> = {}): QuestionDto {
  return {
    id,
    question_number: 1,
    question_type: 'subjective',
    stem_text: `${id} 服务端题干`,
    quality_status: 'active',
    subject: 'math',
    stage: 'high_school',
    grade: 'grade_10',
    difficulty_score: null,
    difficulty_label: null,
    paper_count: 1,
    version: 1,
    created_at: '2026-07-12T00:00:00Z',
    updated_at: '2026-07-12T00:00:00Z',
    options_json: null,
    answer_text: null,
    analysis_text: null,
    solution_text: null,
    key_point_text: null,
    figures: [],
    content_provenance: null,
    pilot_solution: null,
    ...overrides,
  }
}

function step(id: string, action: string, evidence: string[] = []): ProcessingSolutionCardDto['steps'][number] {
  return { id, action, depends_on: [], prerequisites: [], evidence_type: 'derived', evidence_refs: evidence }
}

function solutionCard(overrides: Partial<ProcessingSolutionCardDto> = {}): ProcessingSolutionCardDto {
  return {
    applied_fields: [],
    final_answer: null,
    completeness: { status: 'analyzable', reasons: [], missing: [], conflicts: [] },
    meaning: {
      objects: [],
      representations: [],
      variables: [],
      quantifiers: [],
      conditions: [],
      goal: '',
      fixed_relations: [],
      varying_relations: [],
    },
    steps: [],
    turning_points: [],
    uncertainties: [],
    retrieval_summary: '',
    input_missing_fields: [],
    ...overrides,
  }
}

function featureCard(overrides: Partial<ProcessingFeatureCardDto> = {}): ProcessingFeatureCardDto {
  return {
    ...solutionCard(),
    knowledge: [],
    methods: [],
    unmapped_concepts: [],
    course_scope: { applicable: [], uncertain: false, explanation: '' },
    ...overrides,
  }
}

function processing(id: string, overrides: Partial<QuestionProcessingDto> = {}): QuestionProcessingDto {
  return {
    question_id: id,
    version: 1,
    input_hash: 'hash-1',
    status: 'pending',
    index_status: 'ready',
    index_error: null,
    settings_url: '/settings',
    run: null,
    ...overrides,
  }
}

/** 已完成的生成状态：卡片需要 run.input_hash 与 processing.input_hash 一致才会投影。 */
function readyProcessing(
  id: string,
  result: ProcessingSolutionCardDto | ProcessingFeatureCardDto,
  overrides: Partial<QuestionProcessingDto> = {},
): QuestionProcessingDto {
  return processing(id, {
    status: 'ready',
    run: {
      id: `run-${id}`,
      status: 'ready',
      input_hash: 'hash-1',
      created_at: '2026-07-12T00:00:00Z',
      started_at: '2026-07-12T00:00:00Z',
      finished_at: '2026-07-12T00:01:00Z',
      attempts: 1,
      error_code: null,
      error_message: null,
      protocol_version: 'v1',
      catalog_version: 'c1',
      mode: 'solution',
      model: { model_name: 'test-model', config_version: 1, process_policy_version: 1 },
      result,
    },
    ...overrides,
  })
}

function dimension(overrides: Partial<MetadataDimensionView> = {}): MetadataDimensionView {
  return {
    review_status: 'unrecorded',
    applicability: 'current',
    current_assessment: null,
    current_source: null,
    legacy: false,
    calibration_status: null,
    stale: false,
    latest_suggestion: null,
    latest_decision: null,
    ...overrides,
  }
}

function metadata(id: string, overrides: Partial<QuestionMetadataDto> = {}): QuestionMetadataDto {
  return {
    question_id: id,
    version: 1,
    has_metadata: false,
    legacy: false,
    dimensions: { knowledge: dimension(), difficulty: dimension() },
    latest_run: null,
    ...overrides,
  }
}

/** 记录所有非只读请求：用来证明浏览、打开弹窗与取消都不会触发生成。 */
const writeLog: string[] = []

function observeWrites({ request }: { request: Request }) {
  if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method.toUpperCase())) {
    writeLog.push(`${request.method} ${new URL(request.url).pathname}`)
  }
}

beforeEach(() => {
  writeLog.length = 0
  server.events.on('request:start', observeWrites)
})

afterEach(() => {
  server.events.removeListener('request:start', observeWrites)
})

/** 试卷详情与题目列表的只读响应。 */
function paperReads(items: PaperQuestionDto[]) {
  let questionLoads = 0
  server.use(
    http.get(`${BASE}/papers/:paperId`, () => HttpResponse.json(paper)),
    http.get(`${BASE}/papers/:paperId/questions`, () => {
      questionLoads += 1
      return HttpResponse.json({ items })
    }),
    http.get(`${BASE}/papers/:paperId/processing-history`, () => HttpResponse.json({ items: [] })),
    http.get(`${BASE}/papers/:paperId/audit-events`, () => HttpResponse.json({ items: [] })),
  )
  return { questionLoads: () => questionLoads }
}

/** 题目维度的只读响应，并记录每个题目被读取的入口。 */
function questionReads(
  options: {
    questions?: Record<string, Partial<QuestionDto>>
    processing?: Record<string, QuestionProcessingDto>
    metadata?: Record<string, QuestionMetadataDto>
    sources?: { has_zjw_annotated_source: boolean; items: { id: string; paper_id: string; paper_title: string; source_order: number; question_no: string | null }[] }
  } = {},
) {
  const reads = {
    question: [] as string[],
    papers: [] as string[],
    processing: [] as string[],
    metadata: [] as string[],
    solutionSources: [] as string[],
  }
  server.use(
    http.get(`${BASE}/questions/:questionId`, ({ params }) => {
      const id = String(params.questionId)
      reads.question.push(id)
      return HttpResponse.json(question(id, options.questions?.[id]))
    }),
    http.get(`${BASE}/questions/:questionId/papers`, ({ params }) => {
      reads.papers.push(String(params.questionId))
      return HttpResponse.json({ items: [] })
    }),
    http.get(`${BASE}/questions/:questionId/processing`, ({ params }) => {
      const id = String(params.questionId)
      reads.processing.push(id)
      return HttpResponse.json(options.processing?.[id] ?? processing(id))
    }),
    http.get(`${BASE}/questions/:questionId/metadata`, ({ params }) => {
      const id = String(params.questionId)
      reads.metadata.push(id)
      return HttpResponse.json(options.metadata?.[id] ?? metadata(id))
    }),
    http.get(`${BASE}/questions/:questionId/solution-sources`, ({ params }) => {
      reads.solutionSources.push(String(params.questionId))
      return HttpResponse.json(options.sources ?? { has_zjw_annotated_source: false, items: [] })
    }),
  )
  return reads
}

/** 直接渲染逐题阅读器，用于不需要试卷详情外壳的导航用例。 */
function renderReader(items: ReaderRow[]) {
  return render(
    <PaperReader items={items} paperId={PAPER_ID} paperTitle={PAPER_TITLE} />,
  )
}

describe('paper reader', () => {
  it('opens the paper route on per-question reading and keeps whole-paper browsing reachable', async () => {
    paperReads([
      row(1, { has_zjw_annotated_source: true, solution_source_id: 'source-1' }),
      row(2, { question_type: 'fill_blank' }),
    ])
    const reads = questionReads({ sources: { has_zjw_annotated_source: true, items: [] } })

    render(await PaperPage({ params: Promise.resolve({ paperId: PAPER_ID }) }))

    expect(await screen.findByRole('heading', { name: '第 1 题' })).toBeVisible()
    expect(screen.getByRole('tab', { name: '逐题阅读' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('navigation', { name: '卷内题目导航' })).toBeVisible()
    expect(screen.getAllByRole('region', { name: '题目' })).toHaveLength(1)
    expect(screen.queryByRole('link', { name: '查看详情' })).not.toBeInTheDocument()
    expect(reads.papers).toEqual([])

    const user = userEvent.setup()
    await user.click(screen.getByRole('tab', { name: '整卷浏览' }))

    expect(screen.queryByRole('region', { name: '题目' })).not.toBeInTheDocument()
    expect(screen.getByText('第 2 题题干')).toBeVisible()
    const original = screen.getByRole('link', { name: '原解析（组卷网）' })
    const href = new URL(original.getAttribute('href') ?? '', 'http://localhost:3000')
    expect(href.pathname).toBe('/questions/q-1')
    expect(href.searchParams.get('fromPaper')).toBe(PAPER_ID)
    expect(href.searchParams.get('solutionView')).toBe('original')
    expect(screen.getByRole('link', { name: 'AI 生成解析' })).toBeVisible()
    expect(writeLog).toEqual([])
  })

  it('shows an empty state when the paper has no questions', async () => {
    paperReads([])

    render(await PaperPage({ params: Promise.resolve({ paperId: PAPER_ID }) }))

    expect(await screen.findByText('暂无题目')).toBeVisible()
    expect(screen.queryByRole('navigation', { name: '卷内题目导航' })).not.toBeInTheDocument()
    expect(writeLog).toEqual([])
  })

  it('moves through questions with buttons, arrow keys, and the order query', async () => {
    questionReads()
    window.history.replaceState(null, '', `/papers/${PAPER_ID}?order=2`)

    renderReader([row(1), row(2), row(3)])

    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    expect(screen.getByRole('button', { name: '上一题' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '下一题' })).toBeEnabled()

    const formula = document.createElement('span')
    formula.dataset.mathScroll = ''
    formula.tabIndex = 0
    screen.getByRole('region', { name: /^题目$/ }).append(formula)
    formula.focus()
    expect(fireEvent.keyDown(formula, { key: 'ArrowRight' })).toBe(true)
    expect(screen.getByRole('heading', { name: '第 2 题' })).toBeVisible()
    expect(new URLSearchParams(window.location.search).get('order')).toBe('2')
    formula.remove()

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 3 题' })).toBeVisible()
    expect(new URLSearchParams(window.location.search).get('order')).toBe('3')
    expect(screen.getByRole('button', { name: '下一题' })).toBeDisabled()

    fireEvent.keyDown(window, { key: 'ArrowRight' })
    expect(screen.getByRole('heading', { name: '第 3 题' })).toBeVisible()

    fireEvent.keyDown(window, { key: 'ArrowLeft' })
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    expect(new URLSearchParams(window.location.search).get('order')).toBe('2')

    await user.click(screen.getByRole('button', { name: '上一题' }))
    expect(await screen.findByRole('heading', { name: '第 1 题' })).toBeVisible()
    expect(screen.getByRole('button', { name: '上一题' })).toBeDisabled()
    expect(window.location.pathname).toBe(`/papers/${PAPER_ID}`)
    expect(window.location.hash).toBe('')
    expect(writeLog).toEqual([])
  })

  it('jumps from the directory and narrows it by number, stem, and question type', async () => {
    questionReads()
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([
      row(1, { question_type: 'choice', stem_text: '选择题题干' }),
      row(2, { question_type: 'fill_blank', stem_text: '填空题题干' }),
      row(3, { question_type: 'subjective', stem_text: '解答题题干' }),
    ])
    await screen.findByRole('heading', { name: '第 1 题' })

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '题目目录，当前第 1 题，共 3 题' }))
    const directory = screen.getByRole('dialog', { name: '题目目录' })
    expect(directory).toHaveAttribute('open')
    expect(within(directory).getAllByRole('button', { name: /^第 \d+ 题/ })).toHaveLength(3)

    // 目录打开时键盘不切题。
    fireEvent.keyDown(window, { key: 'ArrowRight' })
    expect(screen.getByRole('heading', { name: '第 1 题' })).toBeVisible()

    await user.type(within(directory).getByLabelText('搜索题号或题干'), '3')
    expect(within(directory).getAllByRole('button', { name: /^第 \d+ 题/ })).toHaveLength(1)
    await user.click(within(directory).getByRole('button', { name: /^第 3 题/ }))
    expect(await screen.findByRole('heading', { name: '第 3 题' })).toBeVisible()
    expect(directory).not.toHaveAttribute('open')
    expect(new URLSearchParams(window.location.search).get('order')).toBe('3')

    await user.click(screen.getByRole('button', { name: '题目目录，当前第 3 题，共 3 题' }))
    const reopened = screen.getByRole('dialog', { name: '题目目录' })
    await user.selectOptions(within(reopened).getByLabelText('筛选题型'), '填空题')
    expect(within(reopened).getAllByRole('button', { name: /^第 \d+ 题/ })).toHaveLength(1)
    await user.click(within(reopened).getByRole('button', { name: /^第 2 题/ }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()

    await user.click(screen.getByRole('button', { name: '题目目录，当前第 2 题，共 3 题' }))
    const third = screen.getByRole('dialog', { name: '题目目录' })
    await user.type(within(third).getByLabelText('搜索题号或题干'), '不存在')
    expect(within(third).getByText('没有匹配的题目')).toBeVisible()
    await user.click(within(third).getByRole('button', { name: '关闭目录' }))
    expect(third).not.toHaveAttribute('open')
    expect(screen.getByRole('heading', { name: '第 2 题' })).toBeVisible()
    expect(writeLog).toEqual([])
  })

  it('ignores a late response for a question the reader already left', async () => {
    let releaseFirst: (() => void) | undefined
    let firstDetailServed = false
    const firstDetail = new Promise<void>((resolve) => {
      releaseFirst = resolve
    })
    server.use(
      http.get(`${BASE}/questions/:questionId`, async ({ params }) => {
        const id = String(params.questionId)
        if (id === 'q-1') {
          await firstDetail
          firstDetailServed = true
          return HttpResponse.json(question('q-1', { stem_text: '第一题服务端题干', answer_text: '第一题原卷答案' }))
        }
        return HttpResponse.json(question(id, { stem_text: '第二题服务端题干' }))
      }),
      http.get(`${BASE}/questions/:questionId/processing`, ({ params }) => {
        const id = String(params.questionId)
        if (id === 'q-2') {
          return HttpResponse.json(
            readyProcessing(
              'q-2',
              solutionCard({
                final_answer: { text: '第二题答案', step_ids: ['s1'] },
                steps: [step('s1', '先列方程', ['证据乙'])],
              }),
            ),
          )
        }
        return HttpResponse.json(processing(id))
      }),
      http.get(`${BASE}/questions/:questionId/metadata`, ({ params }) =>
        HttpResponse.json(metadata(String(params.questionId))),
      ),
      http.get(`${BASE}/questions/:questionId/solution-sources`, () =>
        HttpResponse.json({ has_zjw_annotated_source: false, items: [] }),
      ),
    )
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([row(1), row(2)])
    expect(await screen.findByLabelText('正在加载题目详情')).toBeVisible()

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    expect(await screen.findByText('第二题服务端题干')).toBeVisible()
    expect(await screen.findByText('第二题答案')).toBeVisible()

    releaseFirst?.()
    await waitFor(() => expect(firstDetailServed).toBe(true))
    await waitFor(() => expect(screen.queryByLabelText('正在加载题目详情')).not.toBeInTheDocument())

    expect(screen.getByRole('heading', { name: '第 2 题' })).toBeVisible()
    expect(screen.getByText('第二题服务端题干')).toBeVisible()
    expect(screen.getByText('第二题答案')).toBeVisible()
    expect(screen.queryByText('第一题服务端题干')).not.toBeInTheDocument()
    expect(screen.queryByText('第一题原卷答案')).not.toBeInTheDocument()
    expect(writeLog).toEqual([])
  })

  it('matches the original solution image to this exact paper occurrence on demand', async () => {
    const reads = questionReads({
      sources: {
        has_zjw_annotated_source: true,
        items: [
          { id: 'source-1', paper_id: PAPER_ID, paper_title: PAPER_TITLE, source_order: 1, question_no: '1' },
          { id: 'source-2', paper_id: '22222222-2222-2222-2222-222222222222', paper_title: '别的试卷', source_order: 2, question_no: '2' },
        ],
      },
    })
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([
      row(1, { question_id: 'q-1', has_zjw_annotated_source: true, solution_source_id: 'source-1' }),
      row(2, { question_id: 'q-1', has_zjw_annotated_source: true, solution_source_id: 'source-2' }),
    ])

    expect(await screen.findByRole('heading', { name: '第 1 题' })).toBeVisible()
    expect(await screen.findByText('暂无 AI 解答')).toBeVisible()
    expect(reads.solutionSources).toEqual([])
    expect(screen.queryByRole('img', { name: '组卷网原解析' })).not.toBeInTheDocument()

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '原卷解析' }))
    const image = await screen.findByRole('img', { name: '组卷网原解析' })
    expect(image).toHaveAttribute('src', '/api/v1/questions/q-1/solution-sources/source-1/image')
    expect(reads.solutionSources).toEqual(['q-1'])

    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    await user.click(await screen.findByRole('button', { name: /^原卷解析/ }))
    expect(await screen.findByText('原解析来源不可用')).toBeVisible()
    expect(screen.queryByRole('img', { name: '组卷网原解析' })).not.toBeInTheDocument()
    expect(writeLog).toEqual([])
  })

  it('keeps sources, real stem/options, textbook, compare view, and knowledge on the card they belong to', async () => {
    const reads = questionReads({
      questions: {
        'q-1': {
          question_type: 'choice',
          stem_text: '第一题真实题干',
          options_json: { A: '选项甲', B: '选项乙' },
          answer_text: '第一题原卷答案',
          content_provenance: { answer: { source: 'original', content_hash: 'hash-a' } },
          textbook: {
            state: 'linked',
            source: 'manual',
            revision: 1,
            catalog_version: 'v1',
            reason: null,
            links: [
              {
                node_id: 'node-1',
                scope_key: 'whole',
                role: 'primary',
                display_path: ['必修一', '集合'],
                printed_page: 12,
                evidence: '题干含集合',
              },
            ],
          },
        },
        'q-2': { stem_text: '第二题真实题干', answer_text: '第二题原卷答案' },
      },
      processing: {
        'q-1': readyProcessing(
          'q-1',
          featureCard({
            final_answer: { text: '第一题AI答案', step_ids: ['s1'] },
            steps: [step('s1', '第一步推导', ['证据甲'])],
            knowledge: [
              { stable_id: 'k1', name: '核心概念甲', role: 'core', course_scope: '必修一', evidence_refs: ['证据甲'] },
            ],
            course_scope: { applicable: ['必修一'], uncertain: false, explanation: '' },
          }),
        ),
      },
    })
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([row(1, { question_id: 'q-1' }), row(2, { question_id: 'q-2' })])

    expect(await screen.findByText('第一题真实题干')).toBeVisible()
    expect(screen.getByText('选项甲')).toBeVisible()
    expect(screen.getByText('选项乙')).toBeVisible()
    expect(screen.getByRole('region', { name: '沪教版教材章节' })).toBeVisible()
    expect(screen.getByText('集合')).toBeVisible()
    expect(reads.papers).toEqual([])

    expect(await screen.findByText('第一题AI答案')).toBeVisible()
    expect(screen.getByText('第一步推导')).toBeVisible()
    const evidence = screen.getByRole('complementary', { name: '知识与难度' })
    expect(await within(evidence).findByText('核心概念甲')).toBeVisible()
    expect(within(evidence).queryByText('证据甲')).not.toBeInTheDocument()

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '对照' }))
    expect(await screen.findByText('第一题AI答案')).toBeVisible()
    expect(await screen.findByText('第一题原卷答案')).toBeVisible()
    expect(screen.getByText('原文识别')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '原卷解析' }))
    expect(await screen.findByText('第一题原卷答案')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    expect(await screen.findByText('第二题真实题干')).toBeVisible()
    expect(screen.queryByText('第一题原卷答案')).not.toBeInTheDocument()
    expect(screen.queryByText('第一题AI答案')).not.toBeInTheDocument()
    expect(screen.queryByText('核心概念甲')).not.toBeInTheDocument()
    expect(screen.queryByText('证据甲')).not.toBeInTheDocument()
    expect(await screen.findByText('暂无知识点与方法')).toBeVisible()
    expect(screen.getByText('暂无三维评估')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '题库解析' }))
    expect(await screen.findByText('第二题原卷答案')).toBeVisible()
    expect(screen.getByText('来源未标注')).toBeVisible()
    expect(writeLog).toEqual([])
  })

  it('never starts generation while browsing questions', async () => {
    paperReads([row(1), row(2)])
    const reads = questionReads()

    render(await PaperPage({ params: Promise.resolve({ paperId: PAPER_ID }) }))
    expect(await screen.findByRole('heading', { name: '第 1 题' })).toBeVisible()
    expect(await screen.findByText('暂无 AI 解答')).toBeVisible()

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: '题目目录，当前第 2 题，共 2 题' }))
    await user.click(screen.getByRole('button', { name: '关闭目录' }))

    expect(reads.processing.length).toBeGreaterThan(0)
    expect(writeLog).toEqual([])
    expect(screen.queryByRole('dialog', { name: '生成答案与解析' })).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: '生成难度与知识点' })).not.toBeInTheDocument()
  })

  it('confirms before generating solution inline and cancels without writing', async () => {
    paperReads([row(1, { stem_text: '列表里的旧题干' })])
    questionReads({ questions: { 'q-1': { stem_text: '服务端真实题干' } } })

    render(await PaperPage({ params: Promise.resolve({ paperId: PAPER_ID }) }))
    expect(await screen.findByText('服务端真实题干')).toBeVisible()
    expect(within(screen.getByRole('region', { name: '题目' })).queryByText('列表里的旧题干')).not.toBeInTheDocument()
    expect(await screen.findByText('暂无 AI 解答')).toBeVisible()

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '生成答案与解析' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('heading', { name: '确认生成答案与解析' })).toBeVisible()
    expect(dialog).toHaveTextContent('可能产生模型费用')
    expect(writeLog).toEqual([])

    await user.click(within(dialog).getByRole('button', { name: '返回' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(writeLog).toEqual([])
  })

  it('expands inline metadata generation from the evidence panel and collapses without writing', async () => {
    paperReads([row(1, { stem_text: '列表里的旧题干' })])
    questionReads({ questions: { 'q-1': { stem_text: '服务端真实题干' } } })

    render(await PaperPage({ params: Promise.resolve({ paperId: PAPER_ID }) }))
    expect(await screen.findByText('暂无三维评估')).toBeVisible()

    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: '生成难度与知识点' }))
    expect(await screen.findByLabelText('课程范围')).toBeVisible()
    expect(screen.getByRole('button', { name: '发起分析' })).toBeDisabled()
    expect(writeLog).toEqual([])

    await user.click(screen.getByRole('button', { name: '收起' }))
    await waitFor(() => expect(screen.queryByLabelText('课程范围')).not.toBeInTheDocument())
    expect(writeLog).toEqual([])
  })

  it('writes solution preview only after decision confirmation and shows the refreshed answer', async () => {
    paperReads([row(1)])
    const previewCard = solutionCard({
      final_answer: { text: '新生成的答案', step_ids: ['s1'] },
      steps: [step('s1', '先求导再比较', ['证据丙'])],
    })
    const previewRun: NonNullable<QuestionProcessingDto['run']> = {
      id: 'run-preview-q-1',
      status: 'ready',
      input_hash: 'hash-1',
      created_at: '2026-07-12T00:00:00Z',
      started_at: '2026-07-12T00:00:00Z',
      finished_at: '2026-07-12T00:01:00Z',
      attempts: 1,
      error_code: null,
      error_message: null,
      protocol_version: 'v1',
      catalog_version: 'c1',
      mode: 'solution',
      model: { model_name: 'test-model', config_version: 1, process_policy_version: 1 },
      result: previewCard,
    }
    let state = processing('q-1', { preview_run: null, requires_preview: true })
    const posts: unknown[] = []
    const decisions: Array<{ runId: string; body: unknown }> = []

    server.use(
      http.get(`${BASE}/questions/:questionId`, ({ params }) =>
        HttpResponse.json(question(String(params.questionId))),
      ),
      http.get(`${BASE}/questions/:questionId/processing`, () => HttpResponse.json(state)),
      http.get(`${BASE}/questions/:questionId/metadata`, ({ params }) =>
        HttpResponse.json(metadata(String(params.questionId))),
      ),
      http.post(`${BASE}/questions/:questionId/processing`, async ({ request }) => {
        posts.push(await request.json())
        state = processing('q-1', { preview_run: previewRun })
        return HttpResponse.json(state)
      }),
      http.post(`${BASE}/questions/:questionId/processing/:runId/decision`, async ({ params, request }) => {
        decisions.push({ runId: String(params.runId), body: await request.json() })
        state = readyProcessing('q-1', previewCard, { preview_run: null })
        return HttpResponse.json(state)
      }),
    )

    render(await PaperPage({ params: Promise.resolve({ paperId: PAPER_ID }) }))
    expect(await screen.findByText('暂无 AI 解答')).toBeVisible()

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '重新生成解答' }))
    const confirm = await screen.findByRole('dialog')
    expect(within(confirm).getByRole('heading', { name: '确认重新生成答案与解析' })).toBeVisible()
    expect(writeLog).toEqual([])
    await user.click(within(confirm).getByRole('button', { name: '确认生成' }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0]).toMatchObject({ version: 1, input_hash: 'hash-1', mode: 'solution', preview: true })
    expect(writeLog).toEqual(['POST /api/v1/questions/q-1/processing'])

    const preview = await screen.findByRole('region', { name: '新解答预览' })
    expect(preview).toHaveTextContent('新生成的答案')
    expect(screen.getByRole('button', { name: '查看解答预览' })).toBeVisible()

    await user.click(within(preview).getByRole('button', { name: '保存解答' }))
    await waitFor(() => expect(decisions).toHaveLength(1))
    expect(decisions[0]).toEqual({
      runId: 'run-preview-q-1',
      body: { action: 'save', version: 1, input_hash: 'hash-1' },
    })

    expect(await screen.findByText('新生成的答案')).toBeVisible()
    expect(screen.queryByRole('region', { name: '新解答预览' })).not.toBeInTheDocument()
    expect(screen.queryByText('暂无 AI 解答')).not.toBeInTheDocument()
  })

  it('keeps the reader read-only when the question request fails', async () => {
    paperReads([row(1)])
    questionReads()
    server.use(
      http.get(`${BASE}/questions/:questionId`, () =>
        HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'boom' } }, { status: 500 }),
      ),
    )

    render(await PaperPage({ params: Promise.resolve({ paperId: PAPER_ID }) }))
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(screen.queryByRole('button', { name: '生成答案与解析' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '生成难度与知识点' })).not.toBeInTheDocument()
    expect(writeLog).toEqual([])
  })

  it('displays formal 3D current and suggestion difficulty without percentage scores, and shows 待定 when unknown', async () => {
    const matrixDims = (thinkingLevel: string | null, uncertain = false) => [
      {
        key: 'knowledge',
        name: '知识广度',
        level: 'L2',
        uncertain: false,
        score: null,
        max_score: null,
        evidence_type: 'source',
        evidence_ref: 'step:1',
        note: '',
      },
      {
        key: 'computation',
        name: '运算复杂度',
        level: 'L3',
        uncertain: false,
        score: null,
        max_score: null,
        evidence_type: 'derived',
        evidence_ref: 'step:1',
        note: '',
      },
      {
        key: 'thinking',
        name: '思维深度',
        level: thinkingLevel,
        uncertain,
        score: null,
        max_score: null,
        evidence_type: 'derived',
        evidence_ref: 'step:2',
        note: '',
      },
    ]

    const currentAssessment = {
      id: 'assess-current',
      source: 'model',
      created_at: '2026-07-12T00:00:00Z',
      question_version: 1,
      input_hash: 'hash-1',
      calibration_status: 'uncalibrated',
      legacy: false,
      run_id: 'run-current',
      parent_assessment_id: null,
      difficulty_scheme: 'matrix_v2',
      difficulty_total_score: null,
      difficulty_final_score: null,
      difficulty_label: '较难',
      issues: null,
    }
    const suggestionAssessment = {
      ...currentAssessment,
      id: 'assess-sug',
      run_id: 'run-sug',
      difficulty_label: '中等',
    }
    const unknownAssessment = {
      ...currentAssessment,
      id: 'assess-unknown',
      run_id: 'run-unknown',
      difficulty_label: null,
    }

    questionReads({
      metadata: {
        'q-1': metadata('q-1', {
          has_metadata: true,
          dimensions: {
            knowledge: dimension(),
            difficulty: dimension({
              review_status: 'confirmed',
              current_assessment: currentAssessment,
              difficulty: {
                scheme: 'matrix_v2',
                dimensions: matrixDims('L4'),
                total_score: null,
                final_score: null,
                label: '较难',
                uncertain_dimensions: [],
              },
            }),
          },
        }),
        'q-2': metadata('q-2', {
          has_metadata: true,
          dimensions: {
            knowledge: dimension(),
            difficulty: dimension({
              review_status: 'suggested',
              latest_suggestion: suggestionAssessment,
            }),
          },
          latest_run: {
            id: 'run-sug',
            status: 'succeeded',
            course_scope: 'hs_required',
            created_at: '2026-07-12T00:00:00Z',
            error_code: null,
            stop_reason: null,
          },
        }),
        'q-3': metadata('q-3', {
          has_metadata: true,
          dimensions: {
            knowledge: dimension(),
            difficulty: dimension({
              review_status: 'suggested',
              latest_suggestion: unknownAssessment,
            }),
          },
          latest_run: {
            id: 'run-unknown',
            status: 'succeeded',
            course_scope: 'hs_required',
            created_at: '2026-07-12T00:00:00Z',
            error_code: null,
            stop_reason: null,
          },
        }),
      },
    })

    server.use(
      http.get(`${BASE}/questions/:questionId/metadata-runs/:runId`, ({ params }) => {
        const questionId = String(params.questionId)
        const runId = String(params.runId)
        const payload: MetadataRunDto = {
          run_id: runId,
          question_id: questionId,
          status: 'succeeded',
          course_scope: 'hs_required',
          question_version: 1,
          error_code: null,
          error_message: null,
          stop_reason: null,
          budget: { max_calls: 1, used_calls: 1, remaining_calls: 0 },
          assessment: runId === 'run-sug'
            ? {
                assessment_id: 'assess-sug',
                source: 'model',
                calibration_status: 'uncalibrated',
                difficulty_scheme: 'matrix_v2',
                difficulty_total_score: null,
                difficulty_final_score: null,
                difficulty_label: '中等',
                knowledge_entries: [],
                difficulty_dimensions: matrixDims('L2'),
                issues: null,
                evidence: null,
              }
            : {
                assessment_id: 'assess-unknown',
                source: 'model',
                calibration_status: 'uncalibrated',
                difficulty_scheme: 'matrix_v2',
                difficulty_total_score: null,
                difficulty_final_score: null,
                difficulty_label: null,
                knowledge_entries: [],
                difficulty_dimensions: matrixDims(null, true),
                issues: null,
                evidence: null,
              },
        }
        return HttpResponse.json(payload)
      }),
    )
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([row(1), row(2), row(3)])

    // q-1: confirmed current 3D
    const aside1 = await screen.findByRole('complementary', { name: '知识与难度' })
    expect(await within(aside1).findByRole('heading', { name: '三维难度' })).toBeVisible()
    expect(within(aside1).getByText('较难')).toBeVisible()
    expect(within(aside1).getByText('知识广度')).toBeVisible()
    expect(within(aside1).getByText('L2')).toBeVisible()
    expect(within(aside1).getByText('运算复杂度')).toBeVisible()
    expect(within(aside1).getByText('L3')).toBeVisible()
    expect(within(aside1).getByText('思维深度')).toBeVisible()
    expect(within(aside1).getByText('L4')).toBeVisible()
    expect(aside1.textContent).not.toContain('/ 100')

    // q-2: suggested 3D via metadata-runs
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    const aside2 = screen.getByRole('complementary', { name: '知识与难度' })
    expect(await within(aside2).findByRole('heading', { name: '三维难度' })).toBeVisible()
    expect(await within(aside2).findByText('中等')).toBeVisible()
    expect(within(aside2).getByText('知识广度')).toBeVisible()
    expect(within(aside2).getByText('运算复杂度')).toBeVisible()
    expect(within(aside2).getByText('思维深度')).toBeVisible()
    expect(aside2.textContent).not.toContain('/ 100')

    // q-3: unknown dimension -> 待定, never percentage score
    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 3 题' })).toBeVisible()
    const aside3 = screen.getByRole('complementary', { name: '知识与难度' })
    expect(await within(aside3).findByRole('heading', { name: '三维难度' })).toBeVisible()
    expect(await within(aside3).findAllByText('待定')).toHaveLength(2)
    expect(aside3.textContent).not.toContain('/ 100')
    expect(writeLog).toEqual([])
  })

  it('does not let old pilot_solution shadow same-version formal 3D difficulty and never links formal evidence to pilot steps', async () => {
    const pilot: PaperPilotSolution = {
      n: 1,
      batch: 'batch-1',
      version: 1,
      answer: '试评答案 x=2',
      entry: '先分离变量再求导',
      steps: ['试评步骤一：移项整理'],
      verification: '代入 x=2 成立',
      pitfall: '注意定义域 x>0',
      recheck: '',
      knowledge: [{ name: '旧试评知识点', note: '试评依据', role: 'core' }],
      methods: [{ name: '旧试评方法', note: '' }],
      difficulty: [
        { key: 'logic', name: '逻辑推理', level: 'L3', score: 3, max_score: 5, evidence_ref: 'step:1', note: '旧八维' },
      ],
      score: 72,
      correction: null,
      review_owner: null,
      review_reasons: [],
      options_json: null,
      answer_text: null,
      solution_text: null,
      figures: [],
    }
    const formalAssessment = {
      id: 'assess-formal',
      source: 'model',
      created_at: '2026-07-12T00:00:00Z',
      question_version: 1,
      input_hash: 'hash-1',
      calibration_status: 'uncalibrated',
      legacy: false,
      run_id: 'run-formal',
      parent_assessment_id: null,
      difficulty_scheme: 'matrix_v2',
      difficulty_total_score: null,
      difficulty_final_score: null,
      difficulty_label: '较难',
      issues: null,
    }
    questionReads({
      questions: { 'q-1': { version: 1, pilot_solution: pilot } },
      metadata: {
        'q-1': metadata('q-1', {
          version: 1,
          has_metadata: true,
          dimensions: {
            knowledge: dimension(),
            difficulty: dimension({
              review_status: 'confirmed',
              current_assessment: formalAssessment,
              difficulty: {
                scheme: 'matrix_v2',
                dimensions: [
                  { key: 'knowledge', name: '知识广度', level: 'L2', uncertain: false, score: null, max_score: null, evidence_type: 'source', evidence_ref: 'step:1', note: '' },
                  { key: 'computation', name: '运算复杂度', level: 'L3', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:1', note: '' },
                  { key: 'thinking', name: '思维深度', level: 'L4', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:1', note: '' },
                ],
                total_score: null,
                final_score: null,
                label: '较难',
                uncertain_dimensions: [],
              },
            }),
          },
        }),
      },
    })
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([row(1, { question_id: 'q-1', pilot_solution: pilot })])

    // 保留同版本试评解答内容
    expect(await screen.findByText('试评答案 x=2')).toBeVisible()
    expect(screen.getByText('试评步骤一：移项整理')).toBeVisible()

    // 正式三维结果不被旧试评（72分/八维）遮蔽
    const aside = screen.getByRole('complementary', { name: '知识与难度' })
    expect(await within(aside).findByRole('heading', { name: '三维难度' })).toBeVisible()
    expect(within(aside).getByText('较难')).toBeVisible()
    expect(within(aside).queryByText('旧版八维难度')).not.toBeInTheDocument()
    expect(aside.textContent).not.toContain('72')
    expect(aside.textContent).not.toContain('/ 100')

    // 正式证据不链接到试评步骤（不渲染 "查看步骤 1 ↗" 跳转链接或技术步骤号）
    expect(within(aside).queryByRole('link', { name: /查看步骤 1/ })).not.toBeInTheDocument()
    expect(within(aside).queryByText(/step:1/)).not.toBeInTheDocument()
    expect(writeLog).toEqual([])
  })

  it('hides old 8D metadata and shows 暂无三维评估 while keeping pilot knowledge and solution', async () => {
    const pilot: PaperPilotSolution = {
      n: 1,
      batch: 'batch-1',
      version: 1,
      answer: '试评答案 x=3',
      entry: '',
      steps: ['试评步骤一：直接求解'],
      verification: '',
      pitfall: '',
      recheck: '',
      knowledge: [{ name: '试评知识点甲', note: '试评依据', role: 'core' }],
      methods: [{ name: '试评方法甲', note: '' }],
      difficulty: [
        { key: 'logic', name: '逻辑推理', level: 'L3', score: 3, max_score: 5, evidence_ref: 'step:1', note: '旧八维' },
      ],
      score: 72,
      correction: null,
      review_owner: null,
      review_reasons: [],
      options_json: null,
      answer_text: null,
      solution_text: null,
      figures: [],
    }
    const old8dAssessment = {
      id: 'assess-8d',
      source: 'model',
      created_at: '2026-07-12T00:00:00Z',
      question_version: 1,
      input_hash: 'hash-1',
      calibration_status: 'uncalibrated',
      legacy: false,
      run_id: 'run-8d',
      parent_assessment_id: null,
      difficulty_scheme: null,
      difficulty_total_score: '72',
      difficulty_final_score: 72,
      difficulty_label: '较难',
      issues: null,
    }
    questionReads({
      questions: { 'q-1': { version: 1, pilot_solution: pilot }, 'q-2': { version: 1 } },
      metadata: {
        'q-2': metadata('q-2', {
          version: 1,
          has_metadata: true,
          dimensions: {
            knowledge: dimension(),
            difficulty: dimension({
              review_status: 'confirmed',
              current_assessment: old8dAssessment,
              difficulty: {
                dimensions: [
                  { key: 'logic', name: '逻辑推理', level: 'L3', uncertain: false, score: '3', max_score: '5', evidence_type: 'source', evidence_ref: 'step:1', note: '' },
                ],
                total_score: '72',
                final_score: 72,
                label: '较难',
                uncertain_dimensions: [],
              },
            }),
          },
        }),
      },
    })
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([row(1, { question_id: 'q-1', pilot_solution: pilot }), row(2, { question_id: 'q-2' })])

    // q-1: 旧试评只显示知识解析与解答，难度区只显示“暂无三维评估”
    expect(await screen.findByText('试评答案 x=3')).toBeVisible()
    const aside1 = screen.getByRole('complementary', { name: '知识与难度' })
    expect(await within(aside1).findByText('暂无三维评估')).toBeVisible()
    expect(within(aside1).getByText('试评知识点甲')).toBeVisible()
    expect(within(aside1).getByText('试评方法甲')).toBeVisible()
    expect(aside1.textContent).not.toContain('逻辑推理')
    expect(aside1.textContent).not.toContain('72')
    expect(aside1.textContent).not.toContain('/ 100')

    // q-2: 纯旧八维正式元数据彻底不展示
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    const aside2 = screen.getByRole('complementary', { name: '知识与难度' })
    expect(await within(aside2).findByText('暂无三维评估')).toBeVisible()
    expect(aside2.textContent).not.toContain('逻辑推理')
    expect(aside2.textContent).not.toContain('72')
    expect(aside2.textContent).not.toContain('/ 100')
    expect(writeLog).toEqual([])
  })

  it('prioritizes new 3D suggestion over confirmed old 8D difficulty', async () => {
    const old8dAssessment = {
      id: 'assess-8d-confirmed',
      source: 'model',
      created_at: '2026-07-12T00:00:00Z',
      question_version: 1,
      input_hash: 'hash-1',
      calibration_status: 'uncalibrated',
      legacy: false,
      run_id: 'run-8d',
      parent_assessment_id: null,
      difficulty_scheme: null,
      difficulty_total_score: '72',
      difficulty_final_score: 72,
      difficulty_label: '偏难',
      issues: null,
    }
    const new3dSuggestion = {
      ...old8dAssessment,
      id: 'assess-3d-new',
      run_id: 'run-3d-new',
      difficulty_scheme: 'matrix_v2',
      difficulty_total_score: null,
      difficulty_final_score: null,
      difficulty_label: '中等',
    }
    questionReads({
      metadata: {
        'q-1': metadata('q-1', {
          has_metadata: true,
          dimensions: {
            knowledge: dimension(),
            difficulty: dimension({
              review_status: 'confirmed',
              current_assessment: old8dAssessment,
              latest_suggestion: new3dSuggestion,
              difficulty: {
                dimensions: [
                  { key: 'logic', name: '逻辑推理', level: 'L3', uncertain: false, score: '3', max_score: '5', evidence_type: 'source', evidence_ref: 'step:1', note: '' },
                ],
                total_score: '72',
                final_score: 72,
                label: '偏难',
                uncertain_dimensions: [],
              },
            }),
          },
          latest_run: {
            id: 'run-3d-new',
            status: 'succeeded',
            course_scope: 'hs_required',
            created_at: '2026-07-12T00:00:00Z',
            error_code: null,
            stop_reason: null,
          },
        }),
      },
    })
    server.use(
      http.get(`${BASE}/questions/:questionId/metadata-runs/:runId`, ({ params }) => {
        const payload: MetadataRunDto = {
          run_id: String(params.runId),
          question_id: String(params.questionId),
          status: 'succeeded',
          course_scope: 'hs_required',
          question_version: 1,
          error_code: null,
          error_message: null,
          stop_reason: null,
          budget: { max_calls: 1, used_calls: 1, remaining_calls: 0 },
          assessment: {
            assessment_id: 'assess-3d-new',
            source: 'model',
            calibration_status: 'uncalibrated',
            difficulty_scheme: 'matrix_v2',
            difficulty_total_score: null,
            difficulty_final_score: null,
            difficulty_label: '中等',
            knowledge_entries: [],
            difficulty_dimensions: [
              { key: 'knowledge', name: '知识广度', level: 'L2', uncertain: false, score: null, max_score: null, evidence_type: 'source', evidence_ref: 'step:1', note: '' },
              { key: 'computation', name: '运算复杂度', level: 'L2', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:1', note: '' },
              { key: 'thinking', name: '思维深度', level: 'L3', uncertain: false, score: null, max_score: null, evidence_type: 'derived', evidence_ref: 'step:1', note: '' },
            ],
            issues: null,
            evidence: null,
          },
        }
        return HttpResponse.json(payload)
      }),
    )
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([row(1)])

    const aside = await screen.findByRole('complementary', { name: '知识与难度' })
    expect(await within(aside).findByText('中等')).toBeVisible()
    expect(within(aside).getByText('知识广度')).toBeVisible()
    expect(within(aside).getByText('运算复杂度')).toBeVisible()
    expect(within(aside).getByText('思维深度')).toBeVisible()
    expect(aside.textContent).not.toContain('逻辑推理')
    expect(aside.textContent).not.toContain('72')
    expect(aside.textContent).not.toContain('偏难')
    expect(writeLog).toEqual([])
  })

  it('displays course scope from AI card assessment_scope without being overwritten by historical metadata run.course_scope', async () => {
    const knowledgeAssessment = {
      id: 'assess-k',
      source: 'model',
      created_at: '2026-07-12T00:00:00Z',
      question_version: 1,
      input_hash: 'hash-1',
      calibration_status: null,
      legacy: false,
      run_id: 'run-meta-scope',
      parent_assessment_id: null,
      difficulty_total_score: null,
      difficulty_final_score: null,
      difficulty_label: null,
      issues: null,
    }
    questionReads({
      processing: {
        'q-1': readyProcessing(
          'q-1',
          featureCard({
            assessment_scope: 'hs_required',
            course_scope: { applicable: ['hs_required'], uncertain: false, explanation: '' },
          }),
        ),
        'q-2': readyProcessing(
          'q-2',
          featureCard({
            assessment_scope: 'hs_required_plus_selective',
            course_scope: { applicable: ['hs_required_plus_selective'], uncertain: false, explanation: '' },
          }),
        ),
        'q-3': readyProcessing(
          'q-3',
          featureCard({
            assessment_scope: 'hs_required',
            course_scope: { applicable: ['hs_required'], uncertain: true, explanation: '' },
          }),
        ),
      },
      metadata: {
        'q-1': metadata('q-1', {
          has_metadata: true,
          dimensions: {
            knowledge: dimension({
              review_status: 'confirmed',
              current_assessment: knowledgeAssessment,
              entries: [],
            }),
            difficulty: dimension(),
          },
          latest_run: {
            id: 'run-meta-scope',
            status: 'succeeded',
            course_scope: 'hs_required_plus_selective',
            created_at: '2026-07-12T00:00:00Z',
            error_code: null,
            stop_reason: null,
          },
        }),
        'q-2': metadata('q-2', {
          has_metadata: true,
          dimensions: {
            knowledge: dimension({
              review_status: 'confirmed',
              current_assessment: knowledgeAssessment,
              entries: [],
            }),
            difficulty: dimension(),
          },
          latest_run: {
            id: 'run-meta-scope',
            status: 'succeeded',
            course_scope: 'hs_required',
            created_at: '2026-07-12T00:00:00Z',
            error_code: null,
            stop_reason: null,
          },
        }),
        'q-3': metadata('q-3', {
          has_metadata: true,
          dimensions: {
            knowledge: dimension({
              review_status: 'confirmed',
              current_assessment: knowledgeAssessment,
              entries: [],
            }),
            difficulty: dimension(),
          },
          latest_run: {
            id: 'run-meta-scope',
            status: 'succeeded',
            course_scope: 'hs_required',
            created_at: '2026-07-12T00:00:00Z',
            error_code: null,
            stop_reason: null,
          },
        }),
      },
    })
    server.use(
      http.get(`${BASE}/questions/:questionId/metadata-runs/:runId`, ({ params }) => {
        const questionId = String(params.questionId)
        const payload: MetadataRunDto = {
          run_id: String(params.runId),
          question_id: questionId,
          status: 'succeeded',
          course_scope: questionId === 'q-1' ? 'hs_required_plus_selective' : 'hs_required',
          question_version: 1,
          error_code: null,
          error_message: null,
          stop_reason: null,
          budget: { max_calls: 1, used_calls: 1, remaining_calls: 0 },
          assessment: null,
        }
        return HttpResponse.json(payload)
      }),
    )
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([row(1), row(2), row(3)])

    // q-1: hs_required -> 高中数学必修 (not overwritten by metadata run.course_scope = hs_required_plus_selective)
    const aside1 = await screen.findByRole('complementary', { name: '知识与难度' })
    await waitFor(() => expect(within(aside1).getByText('高中数学必修')).toBeInTheDocument())
    expect(aside1.textContent).not.toContain('高中数学必修与选择性必修')

    // q-2: hs_required_plus_selective -> 高中数学必修与选择性必修 (not overwritten by hs_required)
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    const aside2 = screen.getByRole('complementary', { name: '知识与难度' })
    await waitFor(() => expect(within(aside2).getByText('高中数学必修与选择性必修')).toBeInTheDocument())

    // q-3: uncertain -> 待确定
    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 3 题' })).toBeVisible()
    const aside3 = screen.getByRole('complementary', { name: '知识与难度' })
    await waitFor(() => expect(within(aside3).getByText('待确定')).toBeInTheDocument())
    expect(writeLog).toEqual([])
  })

  it('blocks prev/next/directory and arrow keys while editing and restores navigation after cancel', async () => {
    questionReads({
      questions: {
        'q-1': { stem_text: '第一题真实题干' },
        'q-2': { stem_text: '第二题真实题干' },
      },
    })
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([row(1), row(2)])
    expect(await screen.findByRole('heading', { name: '第 1 题' })).toBeVisible()
    expect(await screen.findByText('第一题真实题干')).toBeVisible()

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '编辑题目' }))
    expect(await screen.findByRole('button', { name: '取消编辑' })).toBeVisible()
    expect(screen.getByRole('button', { name: '上一题' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '下一题' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '题目目录，当前第 1 题，共 2 题' })).toBeDisabled()

    fireEvent.keyDown(window, { key: 'ArrowRight' })
    expect(screen.getByRole('heading', { name: '第 1 题' })).toBeVisible()
    expect(new URLSearchParams(window.location.search).get('order')).toBeNull()

    await user.click(screen.getByRole('button', { name: '取消编辑' }))
    expect(screen.getByRole('button', { name: '下一题' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '题目目录，当前第 1 题，共 2 题' })).toBeEnabled()

    fireEvent.keyDown(window, { key: 'ArrowRight' })
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    expect(await screen.findByText('第二题真实题干')).toBeVisible()
    expect(new URLSearchParams(window.location.search).get('order')).toBe('2')
    expect(writeLog).toEqual([])
  })

  it('scopes getQuestion by paper_id and source_order and keeps compare images isolated across occurrences', async () => {
    const queryLog: Array<{ paperId: string | null; sourceOrder: string | null }> = []
    const makePilot = (answer: string): PaperPilotSolution => ({
      n: 1,
      batch: 'batch-1',
      version: 1,
      answer,
      entry: '',
      steps: [],
      verification: '',
      pitfall: '',
      recheck: '',
      knowledge: [],
      methods: [],
      difficulty: [],
      score: null,
      correction: null,
      review_owner: null,
      review_reasons: [],
      options_json: null,
      answer_text: null,
      solution_text: null,
      figures: [],
    })
    server.use(
      http.get(`${BASE}/questions/:questionId`, ({ params, request }) => {
        const url = new URL(request.url)
        const sourceOrder = url.searchParams.get('source_order')
        queryLog.push({ paperId: url.searchParams.get('paper_id'), sourceOrder })
        return HttpResponse.json(
          question(String(params.questionId), {
            pilot_solution: makePilot(sourceOrder === '2' ? '题次2试评答案' : '题次1试评答案'),
          }),
        )
      }),
      http.get(`${BASE}/questions/:questionId/processing`, ({ params }) =>
        HttpResponse.json(processing(String(params.questionId))),
      ),
      http.get(`${BASE}/questions/:questionId/metadata`, ({ params }) =>
        HttpResponse.json(metadata(String(params.questionId))),
      ),
      http.get(`${BASE}/questions/:questionId/solution-sources`, () =>
        HttpResponse.json({
          has_zjw_annotated_source: true,
          items: [
            { id: 'source-1', paper_id: PAPER_ID, paper_title: PAPER_TITLE, source_order: 1, question_no: '1' },
            { id: 'source-2', paper_id: PAPER_ID, paper_title: PAPER_TITLE, source_order: 2, question_no: '2' },
          ],
        }),
      ),
    )
    window.history.replaceState(null, '', `/papers/${PAPER_ID}`)

    renderReader([
      row(1, { question_id: 'q-1', has_zjw_annotated_source: true, solution_source_id: 'source-1' }),
      row(2, { question_id: 'q-1', has_zjw_annotated_source: true, solution_source_id: 'source-2' }),
    ])

    expect(await screen.findByText('题次1试评答案')).toBeVisible()
    expect(queryLog).toContainEqual({ paperId: PAPER_ID, sourceOrder: '1' })

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '对照' }))
    const img1 = await screen.findByRole('img', { name: '组卷网原解析' })
    expect(img1).toHaveAttribute('src', '/api/v1/questions/q-1/solution-sources/source-1/image')
    expect(screen.getByText('题次1试评答案')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '下一题' }))
    expect(await screen.findByRole('heading', { name: '第 2 题' })).toBeVisible()
    expect(await screen.findByText('题次2试评答案')).toBeVisible()
    expect(screen.queryByText('题次1试评答案')).not.toBeInTheDocument()
    expect(queryLog).toContainEqual({ paperId: PAPER_ID, sourceOrder: '2' })

    await user.click(screen.getByRole('button', { name: '对照' }))
    const img2 = await screen.findByRole('img', { name: '组卷网原解析' })
    expect(img2).toHaveAttribute('src', '/api/v1/questions/q-1/solution-sources/source-2/image')
    expect(screen.getByText('题次2试评答案')).toBeVisible()
    expect(writeLog).toEqual([])
  })
})
