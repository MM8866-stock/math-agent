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
    fireEvent.click(within(panel).getByRole('button', { name: /直接建跟进任务/ }))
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
    fireEvent.click(within(nav).getByRole('button', { name: /^考前避坑清单/ }))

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

  it('阶段复盘简报汇总已攻克成果并支持打印视图', async () => {
    server.use(
      http.get(studentsUrl, () => HttpResponse.json([student])),
      http.get(`${studentsUrl}/s1`, () => HttpResponse.json(emptyProfile)),
      http.get(`${studentsUrl}/s1/sprint-insights`, () => HttpResponse.json(insightsFixture)),
    )

    render(<LearningPage />)
    const nav = await screen.findByRole('navigation', { name: '学情分析模块导航' })
    fireEvent.click(within(nav).getByRole('button', { name: /^阶段复盘简报/ }))
    expect(await screen.findByRole('heading', { name: /阶段学情复盘简报/ })).toBeVisible()
    expect(screen.getByText('4 题')).toBeVisible()
    expect(screen.getByText('函数单调性')).toBeVisible()
  })
})
