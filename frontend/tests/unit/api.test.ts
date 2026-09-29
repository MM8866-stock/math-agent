// 模块职责：前端自动化测试（frontend/tests/unit/api.test.ts）。

import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  approveCandidate,
  getModelProviders,
  listImports,
  listQuestions,
  uploadPdf,
  updatePaper,
} from '@/lib/api'
import { api } from '@/lib/api/client'


describe('shared question bank API', () => {
  afterEach(() => vi.restoreAllMocks())

  it('lists imports with normalized pagination and filters', async () => {
    const response = { items: [], total: 0, page: 2, page_size: 20 }
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: response })

    await expect(listImports({ page: 2, source: 'zjw', title: '' })).resolves.toBe(response)
    expect(get).toHaveBeenCalledWith('/imports', {
      params: { page: 2, page_size: 20, source: 'zjw' },
    })
  })

  it('uploads PDFs with a finite long timeout and caller cancellation', async () => {
    const response = { job_id: 'job-1' }
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: response })
    const controller = new AbortController()
    const options = {
      signal: controller.signal,
    }

    await expect(
      uploadPdf(
        new File(['%PDF-1.7'], '试卷.pdf', { type: 'application/pdf' }),
        { subject: 'math' },
        options,
      ),
    ).resolves.toBe(response)
    expect(post).toHaveBeenCalledWith('/imports/file', expect.any(FormData), {
      timeout: 15 * 60 * 1000,
      onUploadProgress: undefined,
      signal: controller.signal,
    })
  })

  it('updates papers with optimistic version data', async () => {
    const response = { id: 'paper-1', paper_title: '2026年徐汇期末' }
    const patch = vi.spyOn(api, 'patch').mockResolvedValue({ data: response })

    await expect(
      updatePaper('paper-1', { version: 3, paper_title: '2026年徐汇期末' }),
    ).resolves.toBe(response)
    expect(patch).toHaveBeenCalledWith('/papers/paper-1', {
      version: 3,
      paper_title: '2026年徐汇期末',
    })
  })

  it('lists active and provisional questions through the shared endpoint', async () => {
    const response = { items: [], total: 0, page: 1, page_size: 20 }
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: response })

    await expect(listQuestions({ q: '集合' })).resolves.toBe(response)
    expect(get).toHaveBeenCalledWith('/questions', {
      params: { page: 1, page_size: 20, q: '集合' },
    })
  })

  it('maps candidate approval to the review action endpoint', async () => {
    const response = { id: 'question-1', quality_status: 'active' }
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: response })

    await expect(
      approveCandidate('candidate-1', { version: 2, question_version: 4 }),
    ).resolves.toBe(response)
    expect(post).toHaveBeenCalledWith('/question-candidates/candidate-1/approve', {
      version: 2,
      question_version: 4,
    })
  })

  it('loads model providers from the administrator settings endpoint', async () => {
    const response = [{ id: 'provider-1', name: '硅基流动' }]
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: response })

    await expect(getModelProviders()).resolves.toBe(response)
    expect(get).toHaveBeenCalledWith('/settings/model-providers')
  })
})
