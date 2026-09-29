// 模块职责：前端自动化测试（frontend/tests/unit/crop-review-preview.test.tsx）。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { CropReviewJob } from '@/features/imports/crop-review/CropReviewJob'
import { CropReviewWorkspace } from '@/features/imports/crop-review/CropReviewWorkspace'
import { INITIAL_DRAFT, PAGE_COUNT } from '@/features/imports/crop-review/mockData'
import type { RegionDetailDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'

function detail(jobId: string, overrides: Partial<RegionDetailDto> = {}): RegionDetailDto {
  return {
    job_id: jobId,
    revision: 1,
    confirmed_revision: null,
    recognition_mode: 'mineru_llm',
    status: 'awaiting_region_review',
    route: 'text_labels',
    route_reason: null,
    route_note: null,
    page_count: 13,
    questions: [{
      question_key: 'q0001',
      source_order: 1,
      question_no: '1',
      confidence: 0.95,
      valid: true,
      errors: [],
      warnings: [],
      reviewed: true,
      parts: [{ page_no: 1, rect: [100, 100, 800, 400], role: 'question' }],
      preview_urls: [],
    }],
    errors: [],
    low_confidence: [],
    ...overrides,
  }
}

describe('裁剪校对原页预览', () => {
  const created: string[] = []
  const revoked: string[] = []

  beforeEach(() => {
    created.length = 0
    revoked.length = 0
    if (typeof URL.createObjectURL !== 'function') {
      URL.createObjectURL = () => ''
    }
    if (typeof URL.revokeObjectURL !== 'function') {
      URL.revokeObjectURL = () => {}
    }
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      const url = `blob:preview-${created.length}`
      created.push(url)
      return url
    })
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation((url) => {
      revoked.push(String(url))
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('演示模式仍使用模拟试卷，真实原页模式和已传入原图时都不再伪装', () => {
    const props = {
      draft: INITIAL_DRAFT,
      pageCount: PAGE_COUNT,
      title: '裁剪校对',
      subtitle: 'demo',
      footerNote: 'note',
      notice: null,
      dirty: false,
      confirmed: false,
      onDraftChange: () => {},
      onSave: () => {},
      onConfirm: () => {},
      onReset: () => {},
    }
    const { rerender } = render(<CropReviewWorkspace {...props} />)
    expect(screen.getAllByRole('img', { name: '模拟试卷第 2 页' }).length).toBeGreaterThan(0)

    rerender(<CropReviewWorkspace {...props} previewMode="source" />)
    expect(screen.queryByRole('img', { name: /模拟试卷/ })).not.toBeInTheDocument()
    expect(screen.getAllByText('正在加载第 2 页原页…').length).toBeGreaterThan(0)

    rerender(<CropReviewWorkspace {...props} pageImages={{}} />)
    expect(screen.queryByRole('img', { name: /模拟试卷/ })).not.toBeInTheDocument()
  })

  it('按页数加载第 13 页，不预取前面未打开的页', async () => {
    const user = userEvent.setup()
    const calls: string[] = []
    server.use(
      http.get(`${BASE}/imports/:jobId/regions`, ({ params }) => HttpResponse.json(detail(String(params.jobId)))),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, ({ params }) => {
        calls.push(`${params.jobId}:${params.page}`)
        return new HttpResponse(new Blob(['png'], { type: 'image/png' }))
      }),
    )
    render(<CropReviewJob jobId="job-13" />)

    expect(await screen.findByRole('img', { name: '第 1 页原页' })).toBeInTheDocument()
    expect(calls).toEqual(['job-13:1'])
    expect(screen.getByRole('button', { name: /第 13 页/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /第 14 页/ })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /第 13 页/ }))

    await waitFor(() => expect(calls).toContain('job-13:13'))
    expect(calls.filter((call) => call !== 'job-13:1' && call !== 'job-13:13')).toEqual([])
  })

  it('没有 page_count 时用合法片段的最大页码', async () => {
    server.use(
      http.get(`${BASE}/imports/:jobId/regions`, ({ params }) => HttpResponse.json(detail(String(params.jobId), {
        page_count: null,
        questions: [{
          question_key: 'q0001',
          source_order: 1,
          question_no: '1',
          confidence: 0.95,
          valid: true,
          errors: [],
          warnings: [],
          reviewed: true,
          parts: [
            { page_no: 0, rect: [10, 10, 20, 20], role: 'question' },
            { page_no: 13, rect: [100, 100, 800, 400], role: 'question' },
          ],
          preview_urls: [],
        }],
      }))),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, () => new HttpResponse(new Blob(['png'], { type: 'image/png' }))),
    )
    render(<CropReviewJob jobId="job-parts" />)

    const pages = await screen.findByRole('navigation', { name: '试卷页码' })
    expect(pages).toHaveTextContent('第 13 页')
    expect(pages).not.toHaveTextContent('第 14 页')
  })

  it('原页加载失败时给出占位和重试，确认不会当成原件已核对', async () => {
    const user = userEvent.setup()
    const calls: string[] = []
    const confirms: string[] = []
    server.use(
      http.get(`${BASE}/imports/:jobId/regions`, ({ params }) => HttpResponse.json(detail(String(params.jobId), { page_count: 2 }))),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, ({ params }) => {
        calls.push(`${params.page}`)
        if (calls.length === 1) {
          return HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: 'missing' } }, { status: 404 })
        }
        return new HttpResponse(new Blob(['png'], { type: 'image/png' }))
      }),
      http.post(`${BASE}/imports/:jobId/regions/confirm`, ({ params }) => {
        confirms.push(String(params.jobId))
        return HttpResponse.json({ confirmed: true, dispatched: true, revision: 1 })
      }),
    )
    render(<CropReviewJob jobId="job-fail" />)

    expect(await screen.findByText('第 1 页原页加载失败，不能用示意图代替原件。')).toBeInTheDocument()
    expect(screen.getByText('操作失败，请稍后重试。')).toBeInTheDocument()
    expect(screen.queryByRole('img', { name: /模拟试卷/ })).not.toBeInTheDocument()
    expect(screen.getByText(/不能据此确认裁剪/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '确认裁剪结果' }))
    expect(confirms).toEqual([])

    await user.click(screen.getByRole('button', { name: '重试加载第 1 页' }))
    expect(await screen.findByRole('img', { name: '第 1 页原页' })).toBeInTheDocument()
    expect(screen.queryByText('不能据此确认裁剪')).not.toBeInTheDocument()
  })

  it('保存修订不会把已经加载的原页再请求一遍', async () => {
    const user = userEvent.setup()
    const calls: string[] = []
    server.use(
      http.get(`${BASE}/imports/:jobId/regions`, ({ params }) => HttpResponse.json(detail(String(params.jobId)))),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, ({ params }) => {
        calls.push(`${params.jobId}:${params.page}`)
        return new HttpResponse(new Blob(['png'], { type: 'image/png' }))
      }),
      http.put(`${BASE}/imports/:jobId/regions`, ({ params }) => HttpResponse.json(detail(String(params.jobId), { revision: 2 }))),
    )
    render(<CropReviewJob jobId="job-save" />)
    expect(await screen.findByRole('img', { name: '第 1 页原页' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '添加片段' }))
    await user.click(screen.getByRole('button', { name: '保存修订' }))
    expect(await screen.findByText(/裁剪修订 v2 已保存/)).toBeInTheDocument()
    expect(calls).toEqual(['job-save:1'])
  })

  it('切换任务时取消旧请求并换掉缓存，卸载时释放对象 URL', async () => {
    const calls: string[] = []
    let releaseOld: (() => void) | undefined
    server.use(
      http.get(`${BASE}/imports/:jobId/regions`, ({ params }) => HttpResponse.json(detail(String(params.jobId), { page_count: 1 }))),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, async ({ params, request }) => {
        const key = `${params.jobId}:${params.page}`
        calls.push(key)
        if (params.jobId === 'job-old') {
          await new Promise<void>((resolve, reject) => {
            releaseOld = resolve
            request.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
          })
        }
        return new HttpResponse(new Blob([key], { type: 'image/png' }))
      }),
    )
    const view = render(<CropReviewJob jobId="job-old" />)
    await waitFor(() => expect(calls).toContain('job-old:1'))

    view.rerender(<CropReviewJob jobId="job-new" />)
    expect(await screen.findByRole('img', { name: '第 1 页原页' })).toHaveAttribute('src', 'blob:preview-0')
    expect(calls).toContain('job-new:1')
    releaseOld?.()
    await waitFor(() => expect(screen.getByRole('img', { name: '第 1 页原页' })).toHaveAttribute('src', 'blob:preview-0'))
    expect(screen.queryByRole('img', { name: /模拟试卷/ })).not.toBeInTheDocument()

    view.unmount()
    expect(revoked).toContain('blob:preview-0')
  })
})
