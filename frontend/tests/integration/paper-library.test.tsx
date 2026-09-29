// 模块职责：前端自动化测试（frontend/tests/integration/paper-library.test.tsx）。

import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { PaperDetail } from '@/features/papers/PaperDetail'
import { PaperLibrary } from '@/features/papers/PaperLibrary'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const paper = {
  id: 'paper-1',
  paper_title: '2026年徐汇期末',
  source_provider: 'zjw',
  subject: 'math',
  stage: 'high_school',
  grade: 'grade_10',
  semester: null,
  exam_year: 2026,
  region: '徐汇',
  exam_type: '期末',
  source_citation: '2026年徐汇期末',
  question_count: 20,
  current_result_job_id: 'job-current',
  version: 3,
  created_at: '2026-07-12T00:00:00Z',
  updated_at: '2026-07-12T00:00:00Z',
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/papers`, () =>
      HttpResponse.json({ items: [paper], total: 1, page: 1, page_size: 20 }),
    ),
    http.get(`${BASE}/papers/:paperId`, () =>
      HttpResponse.json({
        ...paper,
        source_info: {
          source_external_id: '123',
          source_title: '组卷网页面标题',
          original_filename: 'source-file.pdf',
          source_url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
          canonical_url: 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html',
          standard_file_id: 'file-1',
          content_hash: 'a'.repeat(64),
        },
      }),
    ),
    http.get(`${BASE}/papers/:paperId/questions`, () => HttpResponse.json({ items: [] })),
    http.get(`${BASE}/papers/:paperId/processing-history`, () =>
      HttpResponse.json({ items: [] }),
    ),
    http.get(`${BASE}/papers/:paperId/audit-events`, () => HttpResponse.json({ items: [] })),
  )
})

describe('paper library and detail', () => {
  it('uses editable paper title and hides source filename from the list card', async () => {
    render(<PaperLibrary />)

    expect(await screen.findByText('2026年徐汇期末')).toBeVisible()
    expect(screen.queryByText('source-file.pdf')).not.toBeInTheDocument()
  })

  it('shows only available source-label fields', async () => {
    render(<PaperDetail paperId="paper-1" />)

    expect(await screen.findByText('2026年 · 徐汇 · 期末')).toBeVisible()
    expect(screen.queryByText('来源未知')).not.toBeInTheDocument()
  })

  it('renders repeated formal questions from different source positions without duplicate keys', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    server.use(
      http.get(`${BASE}/papers/:paperId/questions`, () => HttpResponse.json({ items: [
        {
          question_id: 'question-shared', question_number: 1, source_order: 1, question_no: '1',
          question_type: 'choice', stem_text: '第一个来源位置', quality_status: 'active',
          candidate_id: 'candidate-1', candidate_status: 'approved', duplicate_of_question_id: null,
        },
        {
          question_id: 'question-shared', question_number: 1, source_order: 2, question_no: '2',
          question_type: 'choice', stem_text: '第二个来源位置', quality_status: 'active',
          candidate_id: 'candidate-2', candidate_status: 'duplicate', duplicate_of_question_id: 'question-shared',
        },
      ] })),
    )

    render(<PaperDetail paperId="paper-1" />)

    expect(await screen.findByText('第一个来源位置')).toBeVisible()
    expect(screen.getByText('第二个来源位置')).toBeVisible()
    expect(consoleError.mock.calls.some(([message]) => String(message).includes('same key'))).toBe(false)
    consoleError.mockRestore()
  })

  it('keeps local metadata edits when the backend reports a version conflict', async () => {
    server.use(
      http.patch(`${BASE}/papers/:paperId`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'VERSION_CONFLICT',
              message: 'Paper version conflict',
              request_id: 'request-1',
            },
          },
          { status: 409 },
        ),
      ),
    )
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" />)
    const title = await screen.findByLabelText('试卷标题')

    await user.clear(title)
    await user.type(title, '本地修改后的标题')
    await user.click(screen.getByRole('button', { name: '保存试卷信息' }))

    expect(await screen.findByText('数据已被其他操作更新，请刷新后重试。')).toBeVisible()
    await waitFor(() => expect(screen.getByLabelText('试卷标题')).toHaveValue('本地修改后的标题'))
    expect(screen.getByRole('button', { name: '刷新最新数据' })).toBeVisible()
  })

  it('loads later pages instead of stopping at the first twenty papers', async () => {
    const secondPaper = { ...paper, id: 'paper-2', paper_title: '第 21 张试卷' }
    server.use(
      http.get(`${BASE}/papers`, ({ request }) => {
        const page = Number(new URL(request.url).searchParams.get('page') || '1')
        return HttpResponse.json({ items: [page === 1 ? paper : secondPaper], total: 21, page, page_size: 20 })
      }),
    )
    const user = userEvent.setup()
    render(<PaperLibrary />)

    await screen.findByText('2026年徐汇期末')
    await user.click(screen.getByRole('button', { name: '下一页' }))

    expect(await screen.findByText('第 21 张试卷')).toBeVisible()
    expect(screen.getByText('第 2 / 2 页 · 共 21 条')).toBeVisible()
  })

  it('keeps a missing subject visibly empty', async () => {
    server.use(
      http.get(`${BASE}/papers/:paperId`, () =>
        HttpResponse.json({ ...paper, subject: null, source_info: null }),
      ),
    )
    render(<PaperDetail paperId="paper-1" />)

    expect(await screen.findByLabelText('学科')).toHaveValue('')
    expect(within(screen.getByLabelText('学科')).getByRole('option', { name: '未填写' })).toBeVisible()
  })

  it('exposes question, PDF, audit, and administrator cleanup entry points', async () => {
    let cleaned = false
    const current = {
      id: 'job-current', job_type: 'initial_import', status: 'succeeded', stage: 'routing',
      progress: 1, error_code: null, parent_job_id: null, is_current_result: true,
      started_at: null, finished_at: null, created_at: '2026-07-12T00:00:00Z',
    }
    const historical = { ...current, id: 'job-old', status: 'failed', is_current_result: false }
    server.use(
      http.get(`${BASE}/papers/:paperId/questions`, () => HttpResponse.json({ items: [{
        question_id: 'question-1', question_number: 1, source_order: 1, question_no: '1',
        question_type: 'choice', stem_text: '可跳转题目', quality_status: 'active',
        candidate_id: null, candidate_status: null, duplicate_of_question_id: null,
      }] })),
      http.get(`${BASE}/papers/:paperId/processing-history`, () =>
        HttpResponse.json({ items: cleaned ? [current] : [current, historical] }),
      ),
      http.get(`${BASE}/papers/:paperId/audit-events`, () => HttpResponse.json({ items: [{
        id: 'audit-1', action: 'paper.updated', actor_user_id: null, actor_role: 'admin',
        changes: null, reason: '修正标题', evidence: null, created_at: '2026-07-12T00:00:00Z',
      }] })),
      http.delete(`${BASE}/papers/:paperId/historical-results`, () => {
        cleaned = true
        return HttpResponse.json({ deleted: { import_jobs: 1 } })
      }),
    )
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" user={{ name: '管理员', role: 'admin' }} />)

    expect(await screen.findByRole('link', { name: '可跳转题目' })).toHaveAttribute('href', '/questions/question-1?fromPaper=paper-1')
    expect(screen.getByRole('link', { name: '打开标准 PDF' })).toHaveAttribute('href', '/api/v1/papers/paper-1/standard-pdf')
    await user.click(screen.getByRole('tab', { name: '审计记录' }))
    expect(screen.getByText('paper.updated')).toBeVisible()
    expect(screen.getByText('修正标题')).toBeVisible()

    await user.click(screen.getByRole('tab', { name: '处理记录' }))
    await user.click(screen.getByRole('button', { name: '清理全部历史结果' }))
    await user.click(screen.getByRole('button', { name: '确认清理' }))
    await waitFor(() => expect(cleaned).toBe(true))
    expect(screen.queryByRole('button', { name: '清理全部历史结果' })).not.toBeInTheDocument()
  })

  it('hides historical deletion controls from a regular user', async () => {
    server.use(
      http.get(`${BASE}/papers/:paperId/processing-history`, () => HttpResponse.json({ items: [{
        id: 'job-old', job_type: 'initial_import', status: 'failed', stage: 'routing',
        progress: 0.5, error_code: 'FAILED', parent_job_id: null, is_current_result: false,
        started_at: null, finished_at: null, created_at: '2026-07-12T00:00:00Z',
      }] })),
    )
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" user={{ name: '普通用户', role: 'user' }} />)

    await user.click(await screen.findByRole('tab', { name: '处理记录' }))
    expect(screen.queryByRole('button', { name: '删除结果' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '清理全部历史结果' })).not.toBeInTheDocument()
  })

  it('keeps the core detail available when audit loading fails', async () => {
    server.use(
      http.get(`${BASE}/papers/:paperId/audit-events`, () =>
        HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'audit unavailable' } }, { status: 500 }),
      ),
    )
    const user = userEvent.setup()
    render(<PaperDetail paperId="paper-1" />)

    expect(await screen.findByRole('heading', { name: '2026年徐汇期末' })).toBeVisible()
    await user.click(screen.getByRole('tab', { name: '审计记录' }))
    expect(screen.getByText('操作失败，请稍后重试。')).toBeVisible()
  })
})
