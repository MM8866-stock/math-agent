import { render, screen } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import { ReviewPolicySettings } from '@/features/settings/ReviewPolicySettings'
import { server } from '../msw/server'


const BASE = 'http://127.0.0.1:8000/api/v1'
const provider = {
  id: 'provider-1',
  name: '硅基流动',
  provider_type: 'siliconflow',
  api_url: 'https://api.siliconflow.cn/v1',
  enabled: true,
  has_api_key: true,
  key_mask: '****1234',
  connection_status: 'succeeded',
  last_connection_tested_at: '2026-07-14T00:00:00Z',
  version: 2,
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
}
const parameters = {
  dimension: 1024,
  encoding_format: 'float',
  batch_size: 16,
  max_concurrency: 2,
  timeout_seconds: 60,
  max_attempts: 3,
  max_input_tokens: 8192,
  batch_token_budget: 24000,
  vector_text_version: 'question-v1',
  api_path: '/embeddings',
}
const activeBinding = {
  id: 'binding-active',
  purpose: 'question_embedding',
  provider_id: 'provider-1',
  model_name: 'Qwen/Qwen3-Embedding-8B',
  parameters,
  config_version: 1,
  status: 'active',
  enabled: true,
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
}
const failedBinding = {
  ...activeBinding,
  id: 'binding-failed',
  config_version: 2,
  status: 'failed',
  enabled: false,
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/settings/model-providers`, () => HttpResponse.json([provider])),
    http.get(`${BASE}/settings/model-bindings`, () =>
      HttpResponse.json([
        {
          purpose: 'question_embedding',
          active: activeBinding,
          ready: null,
          draft: failedBinding,
          versions: [failedBinding, activeBinding],
        },
      ]),
    ),
    http.get(`${BASE}/settings/review-policy`, () =>
      HttpResponse.json({
        version: 1,
        auto_approve_enabled: true,
        auto_approve_min_confidence: 0.99,
        provisional_min_confidence: 0.95,
        random_sample_rate: 0.05,
        similar_candidate_threshold: 0.92,
        auto_duplicate_threshold: 0.98,
      }),
    ),
  )
})

describe('administrator settings', () => {
  it('never renders the saved provider key', async () => {
    render(<ModelServiceSettings />)

    expect(await screen.findByText('密钥已配置 · ****1234')).toBeVisible()
    expect(screen.queryByDisplayValue('sk-secret-value')).not.toBeInTheDocument()
  })

  it('keeps old embedding configuration active while rebuild fails', async () => {
    render(<ModelServiceSettings />)

    expect(await screen.findByText('已生效')).toBeVisible()
    expect(screen.getByText('重建失败')).toBeVisible()
    expect(screen.getByText('当前检索仍使用原配置')).toBeVisible()
  })

  it('does not render review policy controls for a regular user', () => {
    render(<ReviewPolicySettings user={{ name: '普通用户', role: 'user' }} />)

    expect(screen.getByRole('heading', { name: '无权访问' })).toBeVisible()
    expect(screen.queryByLabelText('自动入库最低置信度')).not.toBeInTheDocument()
  })
})
