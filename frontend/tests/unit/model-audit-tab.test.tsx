// 模块职责：前端自动化测试（frontend/tests/unit/model-audit-tab.test.tsx）。

import { render, screen } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { ModelAuditTab } from '@/features/settings/ModelAuditTab'
import type { ModelAuditEventDto, ModelProviderDto } from '@/lib/api'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'

const provider: ModelProviderDto = {
  id: 'provider-1',
  name: 'workbuddy',
  provider_type: 'custom',
  api_url: 'https://example.invalid/v1',
  enabled: true,
  has_api_key: true,
  key_mask: '****1234',
  connection_status: 'success',
  last_connection_tested_at: '2026-10-04T00:00:00Z',
  version: 3,
  created_at: '2026-10-04T00:00:00Z',
  updated_at: '2026-10-04T00:00:00Z',
  api_style: 'chat_completions',
  header_names: [],
  header_masks: {},
  models: [
    {
      id: 'global:deepseek-v4.1-flash',
      display_name: 'DeepSeek V4.1 Flash',
      alias: null,
      context_window: 128000,
      max_output_tokens: 32768,
      thinking_levels: ['off'],
      default_thinking_level: null,
      supports_reasoning: false,
      supports_chat: true,
      supports_embeddings: false,
      supports_images: null,
      supports_documents: null,
      supports_tools: false,
      supports_structured_output: true,
      supports_temperature: true,
      available_for_subagents: false,
      capabilities: {},
      source: 'custom',
      input_price: '1.0000',
      output_price: '4.0000',
      price_updated_at: '2026-10-04T13:00:00+08:00',
    },
    {
      id: 'unpriced-model',
      display_name: '未定价模型',
      alias: null,
      context_window: 8192,
      max_output_tokens: 4096,
      thinking_levels: ['off'],
      default_thinking_level: null,
      supports_reasoning: false,
      supports_chat: true,
      supports_embeddings: false,
      supports_images: null,
      supports_documents: null,
      supports_tools: false,
      supports_structured_output: false,
      supports_temperature: true,
      available_for_subagents: false,
      capabilities: {},
      source: 'custom',
      input_price: null,
      output_price: null,
      price_updated_at: null,
    },
  ],
}

const sampleAuditEvents: ModelAuditEventDto[] = [
  {
    id: 'audit-2',
    entity_type: 'model_provider',
    entity_id: 'provider-1',
    entity_label: 'workbuddy',
    action: 'model_provider.enabled',
    actor_role: 'admin',
    purpose: null,
    model_name: null,
    changes: { enabled: { old: false, new: true } },
    evidence: null,
    reason: null,
    created_at: '2026-12-07T02:00:00Z',
  },
  {
    id: 'audit-1',
    entity_type: 'model_binding',
    entity_id: 'binding-1',
    entity_label: 'v4',
    action: 'model_binding.activated',
    actor_role: 'admin',
    purpose: 'question_review',
    model_name: 'global:deepseek-v4.1-flash',
    changes: null,
    evidence: { purpose: 'question_review', model_name: 'global:deepseek-v4.1-flash' },
    reason: null,
    created_at: '2026-12-07T01:00:00Z',
  },
]

describe('ModelAuditTab', () => {
  it('loads real chronological audit events and displays configured model prices', async () => {
    server.use(
      http.get(`${BASE}/settings/model-audit-events`, () => HttpResponse.json(sampleAuditEvents)),
    )

    render(<ModelAuditTab providers={[provider]} />)

    expect(await screen.findByText('重新启用服务商')).toBeVisible()
    expect(screen.getByText('启用状态：已停用 → 已启用')).toBeVisible()
    expect(screen.getByText('启用模型绑定')).toBeVisible()
    expect(screen.getByText(/审核模型 · v4/)).toBeVisible()
    expect(screen.getByText(/单价 · DeepSeek V4\.1 Flash：输入 ¥1\.0000 \/ 输出 ¥4\.0000/)).toBeVisible()
    expect(screen.queryByText(/未定价模型/)).toBeNull()
  })
})
