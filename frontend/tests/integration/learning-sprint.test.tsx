import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { LearningPage } from '@/features/learning/LearningPage'
import type { Profile, Student } from '@/lib/api/learning'
import type { MistakeItem, SprintInsights } from '@/lib/api/learningGrading'
import { server } from '../msw/server'

const pushMock = vi.fn()
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: pushMock, replace: vi.fn(), back: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => '/learning',
  useSearchParams: () => new URLSearchParams(),
}))

const studentsUrl = 'http://localhost:3000/api/v1/learning/students'
const student: Student = {
  id: 's1', name: '周同学', version: 1, class_name: '高三一班', term: '冲刺期',
  school: '示范高中', target_rate: 85, access_enabled: true,
}
const emptyProfile: Profile = { student, exams: [], tasks: [] }

const insightsFixture: SprintInsights = {
  range: '30d',
  sources: { total_runs: 3, exam_runs: 1, work_runs: 2 },
  judged: 20,
  correct: 14,
  partial: 2,
  incorrect: 3,
  blank: 1,
  loss_split: {
    recoverable_count: 3,
    capability_count: 3,
    unclassified_count: 0,
    recoverable_lost: 12,
    capability_lost: 18,
    scored_mistake_count: 6,
  },
  causes: { calculation: 2, reading: 1, method: 2 },
  pitfalls: [
    {
      id: 'hs.pitfalls.domain',
      name: '忽略定义域',
      count: 4,
      recent_count: 2,
      sample_work_id: 'w1',
      sample_number: '6',
      sample_stem: '求函数 f(x)=ln(x-1) 的单调区间',
      sample_date: '2026-12-20',
    },
  ],
  topics: [
    {
      id: 'hs.func.mono',
      taxonomy_version_id: '11111111-1111-4111-8111-111111111111',
      name: '函数单调性',
      chapter: { id: 'hs.func', name: '函数' },
      wrong: 3,
      total: 5,
      recent_wrong: 2,
      recent_total: 3,
      earlier_wrong: 1,
      earlier_total: 2,
      lost_points: 10,
      status: 'stubborn',
      priority_score: 145,
      recommended_difficulty: 'estimated_easy',
      recommended_counts: { choice: 2, fill_blank: 3, subjective: 1, proof: 0 },
    },
    {
      id: 'hs.seq.sum',
      taxonomy_version_id: '11111111-1111-4111-8111-111111111111',
      name: '数列求和',
      chapter: { id: 'hs.seq', name: '数列' },
      wrong: 0,
      total: 4,
      recent_wrong: 0,
      recent_total: 2,
      earlier_wrong: 0,
      earlier_total: 2,
      lost_points: 0,
      status: 'stable',
      priority_score: 0,
    },
  ],
  exam_slots: {
    included_exams: 1,
    drill_runs: 1,
    excluded_runs: 2,
    unmatched_items: 0,
    target_score: 127.5,
    avg_full_score: 150,
    recent_avg_score: 118,
    gap_score: 9.5,
    avg_recoverable_lost: 12,
    avg_base_mid_lost: 15,
    zones: [
      {
        zone: 'basic_obj', label: '基础选填 1–8、13–14', tier: 'base',
        exam_count: 2, item_count: 18, avg_score: 40, avg_full: 44, avg_lost: 4,
        score_rate: 90.9, recoverable_lost: 4, capability_lost: 0, stability: 'stable',
        latest_rate: 95.0, prev_avg_rate: 85.0, rate_delta: 10.0,
      },
      {
        zone: 'hard_subj_final', label: '压轴末问 20(3)、21(3)', tier: 'stretch',
        exam_count: 1, item_count: 2, avg_score: 0, avg_full: 18, avg_lost: 18,
        score_rate: 0, recoverable_lost: 0, capability_lost: 18, stability: 'weak',
      },
    ],
  },
  sprint_note: null,
  sprint_note_shared: false,
  mistake_totals: { todo: 2, corrected: 1, mastered: 4 },
}

const mistakesFixture: MistakeItem[] = [
  {
    work_id: 'w1',
    work_title: '高三一模',
    work_kind: null,
    work_date: '2026-12-20',
    page_count: 4,
    index: 5,
    number: '6',
    stem: '求函数 f(x)=ln(x-1) 的单调区间。',
    answer: 'R',
    reference: '(1,+∞)',
    status: 'incorrect',
    score: 0,
    full_score: 4,
    error_cause: 'reading',
    pitfalls: ['忽略定义域'],
    knowledge: ['函数单调性'],
    topics: [{ id: 'hs.func.mono', name: '函数单调性' }],
    chapters: [{ id: 'hs.func', name: '函数' }],
    diagnosis: '未先求定义域 x>1',
    advice: '先写定义域再求导',
    page: 1,
    corrected: false,
    photos: false,
    mastery_status: 'todo',
    source_kind: 'exam',
    exam_id: 'e1',
    days_open: 7,
    stubborn: true,
    fail_count: 2,
  },
]

describe('高三冲刺一对一学情闭环', () => {
  it('展示全口径冲刺洞察、高考题位图，并支持勾选知识点联动组卷与建任务', async () => {
    pushMock.mockClear()
    server.use(
      http.get(studentsUrl, () => HttpResponse.json([student])),
      http.get(`${studentsUrl}/s1`, () => HttpResponse.json(emptyProfile)),
      http.get(`${studentsUrl}/s1/sprint-insights`, () => HttpResponse.json(insightsFixture)),
      http.get(`${studentsUrl}/s1/mistakes`, () => HttpResponse.json(mistakesFixture)),
    )

    render(<LearningPage />)
    const panel = await screen.findByRole('region', { name: '高三冲刺全口径分析' })
    expect(await within(panel).findByText('已融合 1 场正式考试 + 2 份学生作业')).toBeVisible()
    expect(within(panel).getByText('顽固反复')).toBeVisible()
    expect(within(panel).getByText('基础选填 1–8、13–14')).toBeVisible()
    expect(within(panel).getByText('较此前 +10%')).toBeVisible()
    expect(within(panel).getByText('战略暂缓')).toBeVisible()

    // 勾选薄弱知识点 -> 自适应联动智能组卷并自动排除该生旧题
    fireEvent.click(within(panel).getByLabelText('选择知识点 函数单调性'))
    fireEvent.click(within(panel).getByRole('button', { name: /去智能组卷/ }))
    expect(pushMock).toHaveBeenCalledTimes(1)
    expect(pushMock.mock.calls[0][0]).toContain('/paper-composer?')
    expect(pushMock.mock.calls[0][0]).toContain('knowledge_ids=hs.func.mono')
    expect(pushMock.mock.calls[0][0]).toContain('student_id=s1')
    expect(pushMock.mock.calls[0][0]).toContain('exclude_student_id=s1')
    expect(pushMock.mock.calls[0][0]).toContain('difficulty=estimated_easy')

    // 直接建跟进任务应预填标题与学科
    fireEvent.click(within(panel).getByRole('button', { name: /建跟进任务/ }))
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByRole('textbox', { name: /任务内容/ })).toHaveValue('专项突破：函数单调性（完成 6 道变式题并核对错因）')
  })

  it('从易错点红榜进入错题本，支持三态销账与 A4 重做巩固卷预览', async () => {
    let savedStatus: unknown = null
    server.use(
      http.get(studentsUrl, () => HttpResponse.json([student])),
      http.get(`${studentsUrl}/s1`, () => HttpResponse.json(emptyProfile)),
      http.get(`${studentsUrl}/s1/sprint-insights`, () => HttpResponse.json(insightsFixture)),
      http.get(`${studentsUrl}/s1/mistakes`, () => HttpResponse.json(mistakesFixture)),
      http.put(`${studentsUrl}/s1/mistakes/w1/5`, async ({ request }) => {
        savedStatus = await request.json()
        return new HttpResponse(null, { status: 204 })
      }),
    )

    render(<LearningPage />)
    const panel = await screen.findByRole('region', { name: '高三冲刺全口径分析' })
    fireEvent.click(await within(panel).findByRole('button', { name: /忽略定义域/ }))

    expect(await screen.findByRole('heading', { name: '错题本与 A4 重做巩固卷' })).toBeVisible()
    expect(screen.getByText(/二刷仍错 ×2/)).toBeVisible()
    expect(screen.getByText(/顽固 · 已暴露 7 天/)).toBeVisible()

    // 勾选重做并进入 A4 纯题干打印预览
    fireEvent.click(screen.getByLabelText('勾选第 6 题加入重做卷'))
    fireEvent.click(screen.getByRole('button', { name: /预览 \/ 打印重做卷/ }))
    expect(screen.getByRole('heading', { name: '周同学 · 错题重做巩固卷' })).toBeVisible()
    expect(screen.getByText(/独立完成，不翻看原答卷/)).toBeVisible()

    // 返回错题本并切换为已攻克，确认退出「待重做」列表
    fireEvent.click(screen.getByRole('button', { name: /返回错题本/ }))
    const group = screen.getByRole('group', { name: '第 6 题消错状态' })
    fireEvent.click(within(group).getByRole('button', { name: '已攻克' }))
    await waitFor(() => expect(savedStatus).toEqual({ status: 'mastered' }))
    expect(screen.queryByRole('group', { name: '第 6 题消错状态' })).toBeNull()
  })

  it('考前避坑清单支持一键填入初稿并保存老师备忘', async () => {
    let savedNote: unknown = null
    server.use(
      http.get(studentsUrl, () => HttpResponse.json([student])),
      http.get(`${studentsUrl}/s1`, () => HttpResponse.json(emptyProfile)),
      http.get(`${studentsUrl}/s1/sprint-insights`, () => HttpResponse.json(insightsFixture)),
      http.patch(`${studentsUrl}/s1/sprint-note`, async ({ request }) => {
        const body = await request.json() as { sprint_note: string | null; sprint_note_shared?: boolean }
        savedNote = body
        return HttpResponse.json({
          sprint_note: body.sprint_note,
          sprint_note_shared: Boolean(body.sprint_note_shared),
        })
      }),
    )

    render(<LearningPage />)
    const nav = await screen.findByRole('navigation', { name: '学情分析模块导航' })
    fireEvent.click(within(nav).getByRole('button', { name: /^讲义与避坑/ }))
    fireEvent.click(await screen.findByRole('tab', { name: '考前避坑清单' }))

    expect(await screen.findByRole('heading', { name: /个人考前避坑清单/ })).toBeVisible()
    expect(screen.getByText('忽略定义域')).toBeVisible()
    expect(screen.getByText('数列求和（已稳住）')).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: /一键填入题位建议初稿/ }))
    const noteBox = screen.getByRole('textbox', { name: '考场时间与题位取舍备忘' }) as HTMLTextAreaElement
    expect(noteBox.value).toContain('目标得分率 85%')
    fireEvent.click(screen.getByLabelText('同步展示到学生手机端'))
    fireEvent.click(screen.getByRole('button', { name: '保存备忘' }))
    await waitFor(() => expect(savedNote).toMatchObject({ sprint_note_shared: true }))
  })

  it('阶段复盘简报汇总已攻克成果、上海六题段矩阵与两周复测表', async () => {
    let savedPlan: unknown = null
    const matrixInsights: SprintInsights = {
      ...insightsFixture,
      exam_matrix: {
        complete_exams: [
          {
            run_id: 'r1', exam_id: 'e1', name: '综合练习一', exam_date: '2026-10-15', date_estimated: false,
            fill_score: 18, choice_score: 9, objective_score: 27, subjective_score: 38, total_score: 65, total_full: 150,
            page_count: 4, has_photos: true, page_roles: ['question', 'question', 'answer', 'answer'],
          },
          {
            run_id: 'r2', exam_id: 'e2', name: '杨浦区调研', exam_date: '2026-12-25', date_estimated: true,
            fill_score: 34, choice_score: 13, objective_score: 47, subjective_score: 35.5, total_score: 82.5, total_full: 150,
            page_count: 7, has_photos: true, page_roles: null,
          },
        ],
        reference_exams: [],
        band_matrix: [
          {
            band: 'fill_1_8', label: '填空 1–8', standard_full: 34,
            per_exam: [
              { run_id: 'r1', exam_name: '综合练习一', score: 13, full: 34, rate: 38.2 },
              { run_id: 'r2', exam_name: '杨浦区调研', score: 34, full: 34, rate: 100.0 },
            ],
            total_score: 47, total_full: 68, aggregate_rate: 69.1, highlight: 'progress',
          },
          {
            band: 'fill_9_12', label: '填空 9–12', standard_full: 20,
            per_exam: [
              { run_id: 'r1', exam_name: '综合练习一', score: 5, full: 20, rate: 25.0 },
              { run_id: 'r2', exam_name: '杨浦区调研', score: 0, full: 20, rate: 0.0 },
            ],
            total_score: 5, total_full: 40, aggregate_rate: 12.5, highlight: 'cliff',
          },
        ],
        delta_summary: {
          first_name: '综合练习一', latest_name: '杨浦区调研',
          total_delta: 17.5, objective_delta: 20, subjective_delta: -2.5,
        },
      },
      effective_strengths: [
        {
          id: 'hs.seq.sum', name: '数列求和', chapter: { id: 'hs.seq', name: '数列' },
          status: 'stable', evidence: [{ run_id: 'r2', title: '杨浦区调研', date: '2026-12-25', page: 2, has_photos: true }],
        },
      ],
      archive_index: [
        {
          run_id: 'r2', date: '2026-12-25', title: '杨浦区调研', kind_label: '正式考试',
          completeness: 'complete', date_estimated: true, page_count: 7, has_photos: true, page_roles: null,
        },
      ],
      review_plan: [],
    }
    server.use(
      http.get(studentsUrl, () => HttpResponse.json([student])),
      http.get(`${studentsUrl}/s1`, () => HttpResponse.json(emptyProfile)),
      http.get(`${studentsUrl}/s1/sprint-insights`, () => HttpResponse.json(matrixInsights)),
      http.patch(`${studentsUrl}/s1/review-plan`, async ({ request }) => {
        const body = await request.json() as { items: unknown[] }
        savedPlan = body.items
        return HttpResponse.json(body.items)
      }),
    )

    render(<LearningPage />)
    const nav = await screen.findByRole('navigation', { name: '学情分析模块导航' })
    fireEvent.click(within(nav).getByRole('button', { name: /^复盘报告/ }))
    expect(await screen.findByRole('heading', { name: /阶段学情复盘简报/ })).toBeVisible()
    expect(screen.getByText('4 题')).toBeVisible()
    expect(screen.getByText('上海高三 6 题段历次得分矩阵')).toBeVisible()
    expect(screen.getByText('进步明显')).toBeVisible()
    expect(screen.getByText('重点突破')).toBeVisible()
    expect(screen.getByText('六、历次原卷档案索引')).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: /一键填入短板复测初稿/ }))
    fireEvent.click(screen.getByRole('button', { name: /保存复测表/ }))
    await waitFor(() => expect(Array.isArray(savedPlan) && (savedPlan as unknown[]).length === 4).toBe(true))
  })

  it('专项提分讲义支持生成多日讲义、切换教师解析版与移除单题', async () => {
    server.use(
      http.get(studentsUrl, () => HttpResponse.json([student])),
      http.get(`${studentsUrl}/s1`, () => HttpResponse.json(emptyProfile)),
      http.get(`${studentsUrl}/s1/sprint-insights`, () => HttpResponse.json(insightsFixture)),
      http.post(`${studentsUrl}/s1/handout-plan`, () => HttpResponse.json({
        title: '周同学 · 高三数学专项提分讲义',
        student_name: '周同学',
        days: 1,
        total_questions: 1,
        excluded_done_count: 3,
        region_fallback: false,
        shortfall_notes: [],
        schedule: [
          {
            day: 1,
            label: '第 01 天 · 题位专项训练',
            is_checkpoint: false,
            minutes: 40,
            items: [
              {
                question_id: 'q1',
                band: 'subj_20_early',
                band_label: '解答 20 前两问',
                question_type: 'subjective',
                source_paper: '杨浦区一模',
                region: '上海',
                exam_year: 2026,
                question_no: '20',
                stem_student: '已知双曲线方程。(1) 求离心率；(2) 求直线方程。\n【战略截选：本讲义仅训练前两问】',
                truncated_third_part: true,
                answer_text: 'e=√2',
                solution_text: '联立方程消元求解。',
                stem_figures: [],
              },
            ],
          },
        ],
      })),
    )

    render(<LearningPage />)
    const nav = await screen.findByRole('navigation', { name: '学情分析模块导航' })
    fireEvent.click(within(nav).getByRole('button', { name: /^讲义与避坑/ }))
    fireEvent.click(await screen.findByRole('button', { name: /从题库生成多日专项讲义/ }))
    expect(await screen.findByText(/已截选前两问/)).toBeVisible()
    expect(screen.getByText(/已自动避开 3 道近半年已做原题/)).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: '教师解析版' }))
    expect(screen.getByText(/联立方程消元求解/)).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: '移除第 1 天第 1 题' }))
    expect(screen.queryByText(/已截选前两问/)).toBeNull()
  })

  it('学情总览默认收起历次 6 题段明细、支持结论条快捷跳转，且单科无排名隐藏空白卡', async () => {
    const singleSubjectProfile: Profile = {
      student,
      tasks: [],
      exams: [
        {
          id: 'e1',
          version: 1,
          name: '综合练习一',
          exam_date: '2026-10-15',
          category: '阶段测试',
          paper_id: null,
          paper_title: null,
          class_rank: null,
          class_size: null,
          grade_rank: null,
          grade_size: null,
          scores: [{ subject: '数学', score: 65, full_score: 150, class_rank: null, grade_rank: null, class_average: null }],
        },
        {
          id: 'e2',
          version: 1,
          name: '杨浦区调研',
          exam_date: '2026-12-25',
          category: '阶段测试',
          paper_id: null,
          paper_title: null,
          class_rank: null,
          class_size: null,
          grade_rank: null,
          grade_size: null,
          scores: [{ subject: '数学', score: 82.5, full_score: 150, class_rank: null, grade_rank: null, class_average: null }],
        },
      ],
    }
    const matrixInsights: SprintInsights = {
      ...insightsFixture,
      exam_matrix: {
        complete_exams: [
          {
            run_id: 'r1', exam_id: 'e1', name: '综合练习一', exam_date: '2026-10-15', date_estimated: false,
            fill_score: 18, choice_score: 9, objective_score: 27, subjective_score: 38, total_score: 65, total_full: 150,
            page_count: 4, has_photos: true, page_roles: null,
          },
          {
            run_id: 'r2', exam_id: 'e2', name: '杨浦区调研', exam_date: '2026-12-25', date_estimated: true,
            fill_score: 34, choice_score: 13, objective_score: 47, subjective_score: 35.5, total_score: 82.5, total_full: 150,
            page_count: 7, has_photos: true, page_roles: null,
          },
        ],
        reference_exams: [],
        band_matrix: [
          {
            band: 'fill_9_12', label: '填空 9–12', standard_full: 20,
            per_exam: [
              { run_id: 'r1', exam_name: '综合练习一', score: 5, full: 20, rate: 25.0 },
              { run_id: 'r2', exam_name: '杨浦区调研', score: 0, full: 20, rate: 0.0 },
            ],
            total_score: 5, total_full: 40, aggregate_rate: 12.5, highlight: 'cliff',
          },
        ],
        delta_summary: {
          first_name: '综合练习一', latest_name: '杨浦区调研',
          total_delta: 17.5, objective_delta: 20, subjective_delta: -2.5,
        },
      },
      effective_strengths: [],
      archive_index: [],
      review_plan: [],
    }
    // 课前总览默认展示 5 个主入口、待处理原卷提醒条、两周复测过关表，以及短板题段直达讲义
    const enrichedInsights: SprintInsights = {
      ...matrixInsights,
      exam_matrix: {
        ...matrixInsights.exam_matrix!,
        band_matrix: [
          ...matrixInsights.exam_matrix!.band_matrix,
          {
            band: 'subj_20', label: '解答 20', standard_full: 18,
            per_exam: [
              { run_id: 'r1', exam_name: '综合练习一', score: 2, full: 18, rate: 11.1 },
              { run_id: 'r2', exam_name: '杨浦区调研', score: 6, full: 18, rate: 33.3 },
            ],
            total_score: 8, total_full: 36, aggregate_rate: 22.2, highlight: 'cliff',
          },
          {
            band: 'subj_21', label: '解答 21', standard_full: 18,
            per_exam: [
              { run_id: 'r1', exam_name: '综合练习一', score: 1, full: 18, rate: 5.6 },
              { run_id: 'r2', exam_name: '杨浦区调研', score: 3.5, full: 18, rate: 19.4 },
            ],
            total_score: 4.5, total_full: 36, aggregate_rate: 12.5, highlight: 'cliff',
          },
        ],
      },
      archive_index: [
        {
          run_id: 'p1', date: '2026-11-10', title: '期中质量检测', kind_label: '阶段测试',
          completeness: 'partial_reference', date_estimated: false, page_count: 2, has_photos: true,
          status: 'submitted', published: false,
        },
        {
          run_id: 'p2', date: '2026-12-24', title: '未命名作业', kind_label: '作业/练习',
          completeness: 'complete', date_estimated: false, page_count: 4, has_photos: true,
          status: 'ready', published: false,
        },
        {
          run_id: 'p3', date: '2026-10-10', title: '第一次质量检测', kind_label: '阶段测试',
          completeness: 'partial_reference', date_estimated: true, page_count: 3, has_photos: true,
          status: 'ready', published: true,
        },
      ],
      review_plan: [
        { period: '第 1–4 天', tasks: '重做填空 9、10', target: '换数字 4 题对 3 题' },
      ],
    }
    server.use(
      http.get(studentsUrl, () => HttpResponse.json([student])),
      http.get(`${studentsUrl}/s1`, () => HttpResponse.json(singleSubjectProfile)),
      http.get(`${studentsUrl}/s1/sprint-insights`, () => HttpResponse.json(enrichedInsights)),
    )

    render(<LearningPage />)
    const nav = await screen.findByRole('navigation', { name: '学情分析模块导航' })
    // 单科无排名的一对一学生，顶栏收口为 5 个主入口，不出现多科/排名噪声入口
    expect(within(nav).getAllByRole('button')).toHaveLength(5)
    expect(within(nav).queryByRole('button', { name: /^学科分析/ })).toBeNull()
    expect(within(nav).queryByRole('button', { name: /^排名分析/ })).toBeNull()

    const panel = await screen.findByRole('region', { name: '高三冲刺全口径分析' })
    expect(await within(panel).findByText('总分走势与目标')).toBeVisible()
    // 待处理原卷提醒条：包含 submitted 与未发布 ready，不误报已发布的参考卷
    const pendingBar = within(panel).getByRole('region', { name: '待处理原卷提醒' })
    expect(pendingBar).toHaveTextContent('期中质量检测（待批改）')
    expect(pendingBar).toHaveTextContent('未命名作业（待核对）')
    expect(pendingBar).not.toHaveTextContent('第一次质量检测')
    // 两周复测过关表直接在第三区呈现
    expect(within(panel).getByLabelText('两周复测过关标准')).toHaveTextContent('换数字 4 题对 3 题')
    expect(within(panel).getByText('题位诊断与失分结构')).toBeVisible()
    expect(within(panel).getByText('断崖 · 优先抢分')).toBeVisible()
    expect(within(panel).getByText('上次教学闭环与复测验收')).toBeVisible()
    // 历次 6 题段明细默认折叠，可原地展开
    expect(within(panel).queryByText('上海高三 6 题段历次得分矩阵')).toBeNull()
    fireEvent.click(within(panel).getByRole('button', { name: /展开历次 6 题段明细/ }))
    expect(within(panel).getByText('上海高三 6 题段历次得分矩阵')).toBeVisible()

    // 课前快捷备料按钮携带 3 个断崖题段直达专项讲义并自动预选
    fireEvent.click(within(panel).getByRole('button', { name: /按当前短板生成专项讲义/ }))
    expect(await screen.findByRole('heading', { name: '上海高三题位多日专项提分讲义' })).toBeVisible()
    expect(screen.getByRole('button', { name: '填空 9–12' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: '解答 20（前两问）' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: '解答 21（前两问）' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('错题本智能选前 6 道严格限定在当前筛选范围内', async () => {
    const secondMistake: MistakeItem = {
      ...mistakesFixture[0],
      work_id: 'w2',
      index: 2,
      number: '12',
      stem: '数列求通项',
      pitfalls: ['数列首项未验证'],
      topics: [{ id: 'hs.seq.term', name: '数列通项' }],
      stubborn: true,
      days_open: 20,
    }
    server.use(
      http.get(studentsUrl, () => HttpResponse.json([student])),
      http.get(`${studentsUrl}/s1`, () => HttpResponse.json(emptyProfile)),
      http.get(`${studentsUrl}/s1/sprint-insights`, () => HttpResponse.json(insightsFixture)),
      http.get(`${studentsUrl}/s1/mistakes`, () => HttpResponse.json([mistakesFixture[0], secondMistake])),
    )

    render(<LearningPage />)
    const panel = await screen.findByRole('region', { name: '高三冲刺全口径分析' })
    fireEvent.click(await within(panel).findByRole('button', { name: /忽略定义域/ }))
    expect(await screen.findByRole('heading', { name: '错题本与 A4 重做巩固卷' })).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: /智能选中前 6 道/ }))
    expect(screen.getByLabelText('勾选第 6 题加入重做卷')).toBeChecked()
    // 筛选外的第 12 题不能被误选
    expect(screen.queryByLabelText('勾选第 12 题加入重做卷')).toBeNull()
    expect(screen.getByText(/已选 1 题/)).toBeVisible()
  })
})
