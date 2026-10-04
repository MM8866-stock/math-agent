// 模块职责：前端自动化测试（frontend/tests/unit/model-audit-tab.test.tsx）。

import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { ModelAuditTab } from '@/features/settings/ModelAuditTab'
import type { ModelProviderDto } from '@/lib/api'


const provider: ModelProviderDto = {
  id: 'provider-1',
  name: 'workbuddy',
  provider_type: 'custom',
  api_url: 'https://example.invalid/v1',
  enabled: true,
  has_api_key: true,
  key_mask: '****1234',
  connection_status: 'succeeded',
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

describe('ModelAuditTab', () => {
  it('lists the configured price and skips models without one', () => {
    render(<ModelAuditTab providers={[provider]} purposes={[]} />)

    expect(screen.getByText(/单价 · DeepSeek V4\.1 Flash：输入 ¥1\.0000 \/ 输出 ¥4\.0000/)).toBeVisible()
    expect(screen.queryByText(/未定价模型/)).toBeNull()
    expect(screen.getByText(/服务商 · workbuddy/)).toBeVisible()
  })
})
