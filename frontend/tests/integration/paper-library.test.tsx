import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { PaperDetail } from '@/features/papers/PaperDetail'
import { PaperLibrary } from '@/features/papers/PaperLibrary'
import { server } from '../msw/server'


const BASE = 'http://127.0.0.1:8000/api/v1'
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
})
