import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { EmbeddingSimilarityTester } from '@/features/settings/EmbeddingSimilarityTester'
import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const binding = {
  id: 'binding-active',
  purpose: 'question_embedding',
  provider_id: 'provider-1',
  model_name: 'Qwen/Qwen3-Embedding-8B',
  parameters: {
    dimension: 1024,
    encoding_format: 'float' as const,
    batch_size: 16,
    max_concurrency: 1,
    timeout_seconds: 30,
    max_attempts: 1,
    max_input_tokens: 8192,
    batch_token_budget: 16384,
    vector_text_version: 'question-v1' as const,
    api_path: '/embeddings',
  },
  config_version: 3,
  status: 'active',
  namespace_state: 'trusted' as const,
  enabled: true,
  created_at: '2026-09-10T00:00:00Z',
  updated_at: '2026-09-10T00:00:00Z',
}

describe('embedding playground', () => {
  it('shows a dynamic similar-candidate result as evaluation-only', async () => {
    let submitted: unknown = null
    server.use(
      http.post(`${BASE}/settings/playground/embedding-similarity`, async ({ request }) => {
        submitted = await request.json()
        return HttpResponse.json({
          binding_id: binding.id,
          model_name: binding.model_name,
          config_version: 3,
          policy_version: 7,
          evaluation_only: true,
          similarity: 0.942,
          decision: 'similar_candidate',
          thresholds: { similar_candidate: 0.92, auto_duplicate: 0.98 },
          dimensions: 1024,
          duration_ms: 164,
          is_calibrated: false,
          calibration_id: null,
          notice: '两个样本达到建议复核阈值；未写入复核队列。此模型版本尚无阈值校准记录。',
        })
      }),
    )
    const user = userEvent.setup()
    render(<EmbeddingSimilarityTester bindings={[binding]} onRefresh={vi.fn()} />)

    await user.type(screen.getByLabelText('样本 A'), 'x + 1 = 2')
    await user.type(screen.getByLabelText('样本 B'), 'x + 1 = 2')
    await user.click(screen.getByRole('button', { name: '计算相似度' }))

    await waitFor(() => expect(submitted).toEqual({
      binding_id: binding.id,
      text_a: 'x + 1 = 2',
      text_b: 'x + 1 = 2',
    }))
    expect(await screen.findByText('相似度 0.9420')).toBeVisible()
    expect(screen.getByText('建议复核')).toBeVisible()
    expect(screen.getByText('阈值：建议复核 0.9200 · 自动重复 0.9800')).toBeVisible()
    expect(screen.getByText('仅试算，未修改题库。')).toBeVisible()
    expect(screen.getByText('当前模型版本尚无阈值校准记录。')).toBeVisible()
    expect(screen.getByRole('region', { name: '试算结果' })).toHaveAttribute('aria-live', 'polite')
    expect(screen.getAllByText('9/4000 字符')).toHaveLength(2)
    expect(localStorage.getItem('embedding-playground-text-a')).toBeNull()
    expect(sessionStorage.getItem('embedding-playground-text-b')).toBeNull()
  })

  it('does not show a business result after an upstream or limit error', async () => {
    server.use(
      http.post(`${BASE}/settings/playground/embedding-similarity`, () =>
        HttpResponse.json(
          { error: { code: 'RATE_LIMITED', message: 'ignored upstream message' } },
          { status: 429 },
        ),
      ),
    )
    const user = userEvent.setup()
    render(<EmbeddingSimilarityTester bindings={[binding]} onRefresh={vi.fn()} />)

    await user.type(screen.getByLabelText('样本 A'), 'a')
    await user.type(screen.getByLabelText('样本 B'), 'b')
    await user.click(screen.getByRole('button', { name: '计算相似度' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('请求过于频繁，请稍后重试。')
    expect(screen.queryByRole('region', { name: '试算结果' })).not.toBeInTheDocument()
  })

  it('disables inputs while submitting and does not issue a duplicate request', async () => {
    let calls = 0
    server.use(
      http.post(`${BASE}/settings/playground/embedding-similarity`, async () => {
        calls += 1
        await new Promise((resolve) => setTimeout(resolve, 25))
        return HttpResponse.json(result())
      }),
    )
    const user = userEvent.setup()
    render(<EmbeddingSimilarityTester bindings={[binding]} />)
    await user.type(screen.getByLabelText('样本 A'), 'a')
    await user.type(screen.getByLabelText('样本 B'), 'b')
    const submit = screen.getByRole('button', { name: '计算相似度' })
    await user.click(submit)
    expect(submit).toBeDisabled()
    expect(screen.getByLabelText('样本 A')).toBeDisabled()
    await user.click(submit)
    await screen.findByRole('region', { name: '试算结果' })
    expect(calls).toBe(1)
  })

  it('uses accessible tabs and clears trial text when the playground is unmounted', async () => {
    server.use(
      http.get(`${BASE}/settings/model-bindings/llm`, () => HttpResponse.json([])),
      http.get(`${BASE}/settings/mineru-status`, () => HttpResponse.json({ purpose: 'mineru_ocr', read_only: true, source: 'deployment', configured: false, status: 'not_configured' })),
      http.get(`${BASE}/settings/model-providers`, () => HttpResponse.json([])),
      http.get(`${BASE}/settings/model-bindings`, () => HttpResponse.json([{
        purpose: 'question_embedding', active: binding, ready: null, draft: null, versions: [binding], latest_rebuild: null,
      }])),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings user={{ role: 'admin' }} />)
    const playgroundTab = await screen.findByRole('tab', { name: '在线调试' })
    expect(playgroundTab).toHaveAttribute('aria-selected', 'false')
    expect(playgroundTab).toHaveAttribute('aria-controls', 'model-settings-panel-playground')
    await user.click(playgroundTab)
    expect(playgroundTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', 'model-settings-tab-playground')
    await user.type(screen.getByLabelText('样本 A'), '只在本次试算中出现')
    await user.click(screen.getByRole('tab', { name: '模型用途' }))
    await user.click(screen.getByRole('tab', { name: '在线调试' }))
    expect(screen.getByLabelText('样本 A')).toHaveValue('')
  })
})

function result() {
  return {
    binding_id: binding.id,
    model_name: binding.model_name,
    config_version: 3,
    policy_version: 7,
    evaluation_only: true,
    similarity: 0.942,
    decision: 'similar_candidate',
    thresholds: { similar_candidate: 0.92, auto_duplicate: 0.98 },
    dimensions: 1024,
    duration_ms: 164,
    is_calibrated: false,
    calibration_id: null,
    notice: '仅用于试算。',
  }
}
