import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { expect, it } from 'vitest'
import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import type { LlmBindingDto, LlmBindingPurposeDto } from '@/lib/api'
import { server } from '../msw/server'

const provider = { id: 'p1', name: '测试服务商', provider_type: 'openai_compatible', api_url: 'https://example.test/v1', enabled: true, has_api_key: true, key_mask: '****key', connection_status: null, last_connection_tested_at: null, version: 1, created_at: '2026-09-11T00:00:00Z', updated_at: '2026-09-11T00:00:00Z' }
const ready: LlmBindingDto = {
  id: 'ready-2', purpose: 'llm_analyzer', provider_id: 'p1', provider_revision_id: 'r1',
  model_name: 'split-model', parameters: { schema_version: 1, temperature: 0.1, max_tokens: 4096, timeout_seconds: 30, response_format: { type: 'json_object' } },
  config_version: 2, status: 'ready', namespace_state: 'trusted', enabled: true,
  prompt_version: 'model-hub-split-v1', output_schema_version: 'production-split-v1', fallback: null,
  created_at: provider.created_at, updated_at: provider.updated_at,
}

function readHandlers(purposes: () => LlmBindingPurposeDto[]) {
  server.use(
    http.get('*/api/v1/settings/model-providers', () => HttpResponse.json([provider])),
    http.get('*/api/v1/settings/model-bindings', () => HttpResponse.json([])),
    http.get('*/api/v1/settings/model-bindings/llm', () => HttpResponse.json(purposes())),
    http.get('*/api/v1/settings/mineru-status', () => HttpResponse.json({ purpose: 'mineru_ocr', read_only: true, source: 'deployment', configured: true, status: 'configured_unverified' })),
  )
}

it('requires renewed confirmation after a CAS conflict without losing the saved draft', async () => {
  let generation = 3
  let activeId = 'active-1'
  const payloads: Record<string, unknown>[] = []
  readHandlers(() => [{ purpose: 'llm_analyzer', mode: 'managed', generation, active: { ...ready, id: activeId, status: 'active', config_version: 1 }, ready: { ...ready, last_probe: { operation: 'binding_test', status: 'succeeded', tested_at: provider.updated_at, provider_revision_id: 'r1', duration_ms: 32 } }, draft: null, versions: [ready] }])
  server.use(http.post('*/api/v1/settings/model-bindings/ready-2/activate', async ({ request }) => {
    payloads.push(await request.json() as Record<string, unknown>)
    if (payloads.length === 1) {
      generation = 4
      activeId = 'other-admin-active'
      return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: 'conflict' } }, { status: 409 })
    }
    return HttpResponse.json({ binding_id: ready.id, generation: 5, active_binding_id: ready.id, result: {} })
  }))
  const user = userEvent.setup()
  render(<ModelServiceSettings />)
  await user.click(await screen.findByRole('button', { name: '启用切题大模型配置' }))
  expect(screen.getByText('最近配置测试：成功')).toBeVisible()
  expect(screen.getByRole('button', { name: '测试切题大模型草稿' })).toBeDisabled()
  await user.click(screen.getByRole('button', { name: '确认启用' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('重新确认')
  expect(payloads).toHaveLength(1)
  expect(payloads[0]).toMatchObject({ version: 2, expected_generation: 3, expected_active_binding_id: 'active-1' })
  await user.click(screen.getByRole('button', { name: '启用切题大模型配置' }))
  await user.click(screen.getByRole('button', { name: '确认启用' }))
  await waitFor(() => expect(payloads).toHaveLength(2))
  expect(payloads[1]).toMatchObject({ version: 2, expected_generation: 4, expected_active_binding_id: 'other-admin-active' })
  expect(payloads[1].idempotency_key).not.toBe(payloads[0].idempotency_key)
})

it('keeps draft inputs on a save error and requires explicit fallback transfer authorization', async () => {
  readHandlers(() => [{ purpose: 'llm_analyzer', mode: 'legacy', generation: 0, active: null, ready: null, draft: null, versions: [] }])
  const submissions: Record<string, unknown>[] = []
  server.use(http.post('*/api/v1/settings/model-bindings/llm_analyzer/drafts', async ({ request }) => {
    submissions.push(await request.json() as Record<string, unknown>)
    return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: 'conflict' } }, { status: 409 })
  }))
  const user = userEvent.setup()
  render(<ModelServiceSettings />)
  await user.click(await screen.findByRole('button', { name: '新建切题大模型草稿' }))
  await user.type(screen.getByRole('textbox', { name: '模型名称' }), 'new-model')
  await user.click(screen.getByRole('checkbox', { name: '配置独立备用模型' }))
  await user.type(screen.getByRole('textbox', { name: '备用模型名称' }), 'backup-model')
  expect(screen.getByRole('button', { name: '保存 LLM 草稿' })).toBeDisabled()
  await user.click(screen.getByRole('checkbox', { name: /允许将同一输入发送到备用服务商/ }))
  await user.click(screen.getByRole('button', { name: '保存 LLM 草稿' }))
  await waitFor(() => expect(submissions).toHaveLength(1))
  expect(submissions[0]).toMatchObject({ model_name: 'new-model', fallback_data_transfer_authorized: true, fallback: { provider_id: 'p1', model_name: 'backup-model' } })
  expect(screen.getByRole('textbox', { name: '模型名称' })).toHaveValue('new-model')
  expect(screen.getByRole('textbox', { name: '备用模型名称' })).toHaveValue('backup-model')
})

it('shows four purposes, read-only OCR, and creates an immutable LLM draft', async () => {
  let payload: Record<string, unknown> | undefined
  server.use(
    http.get('*/api/v1/settings/model-providers', () => HttpResponse.json([provider])),
    http.get('*/api/v1/settings/model-bindings', () => HttpResponse.json([])),
    http.get('*/api/v1/settings/model-bindings/llm', () => HttpResponse.json(['llm_analyzer', 'llm_auditor'].map((purpose) => ({ purpose, mode: 'legacy', generation: 0, active: null, ready: null, draft: null, versions: [] })))),
    http.get('*/api/v1/settings/mineru-status', () => HttpResponse.json({ purpose: 'mineru_ocr', read_only: true, source: 'deployment', configured: false, status: 'not_configured' })),
    http.get('*/api/v1/settings/model-providers/p1/models', () => HttpResponse.json({ provider_id: 'p1', revision_id: 'r1', models: [{ id: 'split-model', type: 'chat' }], source: 'preset', is_fallback: true, fallback_reason: 'upstream_http_404', stale: false, fetched_at: null })),
    http.post('*/api/v1/settings/model-bindings/llm_analyzer/drafts', async ({ request }) => { payload = await request.json() as Record<string, unknown>; return HttpResponse.json({ id: 'draft' }) }),
  )
  const user = userEvent.setup()
  render(<ModelServiceSettings />)
  expect(await screen.findByRole('heading', { name: '切题大模型' })).toBeVisible()
  expect(screen.getByRole('heading', { name: '审核大模型' })).toBeVisible()
  const ocr = screen.getByRole('article', { name: 'MinerU OCR' })
  expect(within(ocr).getByText('部署配置，只读')).toBeVisible()
  expect(within(ocr).queryByRole('button')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '新建切题大模型草稿' }))
  await user.type(screen.getByRole('textbox', { name: '模型名称' }), 'split-model')
  await user.click(screen.getByRole('button', { name: '保存 LLM 草稿' }))
  await waitFor(() => expect(payload?.model_name).toBe('split-model'))
  expect(payload?.provider_id).toBe('p1')
  expect(payload).not.toHaveProperty('api_url')
  expect(payload).not.toHaveProperty('api_key')
})
