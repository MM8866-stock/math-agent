// 模块职责：前端自动化测试（frontend/tests/unit/imports-ai-review-api.test.ts）。
/**
 * 模块职责：验收重审接口的前端 API 合同——方法与路径、请求体字段名、UUID 原样透传，
 * 以及旧响应缺少 ai_review_retryable_count 时不报错、按 0 语义处理。
 */

import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { getImport, listImports, retryImportAiReview } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'

const dto = (over: Record<string, unknown> = {}) => ({
  id: 'import-1',
  batch_id: 'batch-1',
  paper_id: 'paper-1',
  paper_title: '2026年徐汇期末',
  source: 'zjw',
  status: 'running',
  stage: 'extracting_questions',
  progress: 0.4,
  error_code: null,
  created_at: '2026-10-15T00:00:00Z',
  started_at: '2026-10-15T00:01:00Z',
  finished_at: null,
  retry_count: 0,
  cancel_requested: false,
  stage_states: {},
  ...over,
})

describe('重审接口合同', () => {
  it('POST 到 ai-review/retry，body 只带 operation_id 并原样透传 UUID', async () => {
    const operationId = '6f9619ff-8b86-d011-b42d-00cf4fc964ff'
    let seen: { method: string; path: string; body: unknown } | null = null
    server.use(http.post(`${BASE}/imports/:jobId/ai-review/retry`, async ({ request }) => {
      const url = new URL(request.url)
      seen = { method: request.method, path: url.pathname, body: await request.json() }
      return HttpResponse.json(dto({ ai_review_retryable_count: 0 }), { status: 202 })
    }))

    await expect(retryImportAiReview('import-1', operationId)).resolves.toMatchObject({ id: 'import-1', status: 'running' })
    expect(seen).toEqual({
      method: 'POST',
      path: '/api/v1/imports/import-1/ai-review/retry',
      body: { operation_id: operationId },
    })
  })

  it('重审不接受额外字段，也不把 operation_id 放进查询串', async () => {
    const seen: string[] = []
    server.use(http.post(`${BASE}/imports/:jobId/ai-review/retry`, ({ request }) => {
      seen.push(new URL(request.url).search)
      return HttpResponse.json(dto())
    }))

    await retryImportAiReview('import-1', '11111111-2222-3333-4444-555555555555')
    expect(seen).toEqual([''])
  })

  it('响应缺 ai_review_retryable_count 时按缺省 0 处理，不报错', async () => {
    server.use(
      http.get(`${BASE}/imports`, () => HttpResponse.json({ items: [dto()], total: 1, page: 1, page_size: 20 })),
      http.get(`${BASE}/imports/:jobId`, () => HttpResponse.json(dto())),
    )

    const list = await listImports()
    expect(list.items[0].ai_review_retryable_count).toBeUndefined()
    expect(list.items[0].ai_review_retryable_count ?? 0).toBe(0)
    const detail = await getImport('import-1')
    expect(detail.ai_review_retryable_count ?? 0).toBe(0)
  })

  it('重审失败时把错误原样抛出，调用方据此保留同一 operation_id', async () => {
    server.use(http.post(`${BASE}/imports/:jobId/ai-review/retry`, () =>
      HttpResponse.json({ error: { code: 'RPC_UNAVAILABLE', message: 'rpc unavailable' } }, { status: 503 })))

    await expect(retryImportAiReview('import-1', '11111111-2222-3333-4444-555555555555')).rejects.toBeTruthy()
  })

  it('成功响应携带计数时按服务端数值返回', async () => {
    server.use(http.post(`${BASE}/imports/:jobId/ai-review/retry`, () =>
      HttpResponse.json(dto({ ai_review_retryable_count: 2 }), { status: 202 })))

    const result = await retryImportAiReview('import-1', '11111111-2222-3333-4444-555555555555')
    expect(result.ai_review_retryable_count).toBe(2)
  })
})
