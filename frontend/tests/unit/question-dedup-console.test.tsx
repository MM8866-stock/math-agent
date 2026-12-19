// 模块职责：正式题查重与归并可视化控制台前端单测（frontend/tests/unit/question-dedup-console.test.tsx）。

import { cleanup, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { QuestionDedupConsole } from '@/features/question-dedup/QuestionDedupConsole'
import type {
  DedupCaseListDto,
  DedupConfigUpdateDto,
  DedupOverviewDto,
  ResolveDedupCaseDto,
} from '@/lib/api/question-dedup'
import { renderAsAdministrator } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1/question-dedup'

function makeOverview(): DedupOverviewDto {
  return {
    active_math_questions: 38295,
    awaiting_review_cases: 1,
    resolved_merged_cases: 12,
    resolved_distinct_cases: 3,
    cached_verdicts: 45,
    config: {
      patrol_enabled: false,
      llm_adjudication_enabled: false,
      allow_incomplete_answer_merge: true,
      auto_backfill_assessments: true,
      model_binding_id: '11111111-1111-1111-1111-111111111111',
      daily_llm_limit: 200,
      batch_group_limit: 500,
      today_llm_calls: 0,
      last_patrol_at: null,
      updated_at: '2026-12-20T05:00:00Z',
    },
    available_models: [
      {
        id: '11111111-1111-1111-1111-111111111111',
        purpose: 'question_review',
        model_name: 'global:deepseek-v4.1-flash',
        provider_name: '内置服务',
      },
    ],
    active_run: null,
    recent_runs: [],
  }
}

function makeCases(): DedupCaseListDto {
  return {
    total: 1,
    items: [
      {
        id: 'cccccccc-cccc-cccc-cccc-cccccccccccc',
        cluster_key: 'k1',
        status: 'awaiting_review',
        conflict_type: 'answer_conflict',
        question_numbers: [12001, 15002],
        suggested_winner_id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
        ai_summary: '两份非空答案数值冲突（674 与 626），需人工确认。',
        evidence_json: { source: 'llm' },
        resolved_winner_id: null,
        resolution_note: null,
        resolved_at: null,
        created_at: '2026-12-20T05:05:00Z',
        members: [
          {
            id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
            question_number: 12001,
            version: 1,
            question_type: 'subjective',
            stage: 'high_school',
            grade: '高三',
            stem_text: '求数列前 25 项最大和。',
            options_json: null,
            answer_text: '626',
            solution_text: '由题意得最大和为 626。',
            notes_text: null,
            formulas: null,
            content_provenance: { answer: { source: 'original' } },
            paper_titles: ['上海模拟卷 A'],
            achievements: ['原卷答案', '知识点'],
            merged_into_id: null,
          },
          {
            id: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
            question_number: 15002,
            version: 1,
            question_type: 'subjective',
            stage: 'high_school',
            grade: '高三',
            stem_text: '求数列前 25 项最大和。',
            options_json: null,
            answer_text: '674',
            solution_text: '计算得 674。',
            notes_text: null,
            formulas: null,
            content_provenance: null,
            paper_titles: ['上海模拟卷 B'],
            achievements: ['答案'],
            merged_into_id: null,
          },
        ],
      },
    ],
  }
}

afterEach(() => {
  cleanup()
})

describe('正式题自动查重与归并中心', () => {
  it('支持解耦局部保存策略、触发零修改预演与二次确认自动归并', async () => {
    const user = userEvent.setup()
    let overview = makeOverview()
    const configPatches: DedupConfigUpdateDto[] = []
    const runModes: string[] = []

    const patchSpy = vi.fn(async ({ request }: { request: Request }) => {
      expect(request.headers.get('X-CSRF-Request')).toBe('1')
      const body = (await request.json()) as DedupConfigUpdateDto
      configPatches.push(body)
      overview = { ...overview, config: { ...overview.config, ...body } }
      return HttpResponse.json(overview.config)
    })

    const runSpy = vi.fn(async ({ request }: { request: Request }) => {
      const body = (await request.json()) as { mode: string }
      runModes.push(body.mode)
      return HttpResponse.json(
        {
          id: 'dddddddd-dddd-dddd-dddd-dddddddddddd',
          mode: body.mode,
          status: 'succeeded',
          scanned_questions: 38295,
          candidate_groups: 808,
          deterministic_merged_groups: 800,
          llm_adjudicated_groups: 0,
          llm_merged_groups: 0,
          archived_questions: 880,
          routed_to_review_groups: 8,
          marked_distinct_groups: 0,
          skipped_busy_groups: 0,
          summary_json: {},
          error_message: null,
          started_at: '2026-12-20T05:10:00Z',
          finished_at: '2026-12-20T05:10:05Z',
        },
        { status: 202 },
      )
    })

    server.use(
      http.get(`${BASE}/overview`, () => HttpResponse.json(overview)),
      http.get(`${BASE}/cases`, () => HttpResponse.json(makeCases())),
      http.patch(`${BASE}/config`, patchSpy),
      http.post(`${BASE}/runs`, runSpy),
    )

    renderAsAdministrator(<QuestionDedupConsole />)

    expect(await screen.findByText('正式题自动查重与归并中心')).toBeVisible()
    expect(screen.getByText('题号 #12001')).toBeVisible()

    // 仅开启“后台定时自动巡检”，保存时只提交变更字段
    const saveBtn = screen.getByRole('button', { name: '保存策略设置' })
    expect(saveBtn).toBeDisabled()
    await user.click(screen.getByLabelText(/后台定时自动巡检/))
    expect(saveBtn).toBeEnabled()
    await user.click(saveBtn)
    await waitFor(() => expect(patchSpy).toHaveBeenCalledTimes(1))
    expect(configPatches[0]).toEqual({ patrol_enabled: true })

    // 触发零修改扫描预演
    await user.click(screen.getByRole('button', { name: '一键扫描预演（零修改）' }))
    await waitFor(() => expect(runModes).toEqual(['preview']))

    // 触发自动归并需要经过二次确认弹窗
    const startApplyResp = vi.fn(async ({ request }: { request: Request }) => {
      const body = (await request.json()) as { mode: string }
      runModes.push(body.mode)
      return HttpResponse.json(
        {
          id: 'eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee',
          mode: body.mode,
          status: 'running',
          scanned_questions: 0,
          candidate_groups: 0,
          deterministic_merged_groups: 0,
          llm_adjudicated_groups: 0,
          llm_merged_groups: 0,
          archived_questions: 0,
          routed_to_review_groups: 0,
          marked_distinct_groups: 0,
          skipped_busy_groups: 0,
          summary_json: {},
          error_message: null,
          started_at: '2026-12-20T05:11:00Z',
          finished_at: null,
        },
        { status: 202 },
      )
    })
    server.use(
      http.get(`${BASE}/overview`, () => HttpResponse.json({ ...overview, active_run: null })),
      http.post(`${BASE}/runs`, startApplyResp),
    )
    // 先刷新恢复空闲状态
    await user.click(screen.getByRole('button', { name: '刷新状态' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '立即执行自动归并' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '立即执行自动归并' }))
    expect(await screen.findByText('确认执行全库自动归并？')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '确认执行自动归并' }))
    await waitFor(() => expect(runModes).toEqual(['preview', 'apply']))
  })

  it('支持在冲突裁决台提交合并与标为变式/不同题', async () => {
    const user = userEvent.setup()
    let casesPayload = makeCases()
    const resolvedPayloads: ResolveDedupCaseDto[] = []

    server.use(
      http.get(`${BASE}/overview`, () => HttpResponse.json(makeOverview())),
      http.get(`${BASE}/cases`, () => HttpResponse.json(casesPayload)),
      http.post(`${BASE}/cases/:caseId/resolve`, async ({ request }) => {
        const body = (await request.json()) as ResolveDedupCaseDto
        resolvedPayloads.push(body)
        casesPayload = { total: 0, items: [] }
        return HttpResponse.json({
          case_id: 'cccccccc-cccc-cccc-cccc-cccccccccccc',
          status: body.action === 'merge' ? 'resolved_merged' : 'resolved_distinct',
        })
      }),
    )

    renderAsAdministrator(<QuestionDedupConsole />)
    expect(await screen.findByText('题号 #12001')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '选为主记录并归并' }))
    await waitFor(() => expect(resolvedPayloads).toHaveLength(1))
    expect(resolvedPayloads[0]).toMatchObject({
      action: 'merge',
      winner_question_id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
    })
    expect(await screen.findByText('当前筛选条件下暂无需要处理的冲突组。')).toBeVisible()

    // 再测“标为变式/不同题”分支
    cleanup()
    casesPayload = makeCases()
    renderAsAdministrator(<QuestionDedupConsole />)
    expect(await screen.findByText('题号 #12001')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '标为变式/不同题（永久跳过）' }))
    await waitFor(() => expect(resolvedPayloads).toHaveLength(2))
    expect(resolvedPayloads[1]).toEqual({ action: 'mark_distinct' })
  })
})
