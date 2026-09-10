import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ProviderTab } from '@/features/settings/ProviderTab'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const provider = {
  id: 'provider-1',
  name: '硅基流动',
  provider_type: 'siliconflow',
  api_url: 'https://api.siliconflow.cn/v1',
  target_id: null,
  enabled: true,
  has_api_key: true,
  key_mask: '****1234',
  connection_status: 'succeeded',
  last_connection_tested_at: '2026-09-10T00:00:00Z',
  version: 2,
  created_at: '2026-09-10T00:00:00Z',
  updated_at: '2026-09-10T00:00:00Z',
}

const presets = [
  {
    id: 'siliconflow',
    display_name: '硅基流动',
    provider_type: 'siliconflow',
    api_url: 'https://api.siliconflow.cn/v1',
    target_id: null,
    auth_mode: 'bearer',
    allowed_operations: ['models', 'embedding', 'chat'],
  },
  {
    id: 'target:local-ollama',
    display_name: '本地 Ollama',
    provider_type: 'openai_compatible',
    api_url: null,
    target_id: 'local-ollama',
    auth_mode: 'none',
    allowed_operations: ['models', 'embedding'],
  },
]

beforeEach(() => {
  server.use(http.get(`${BASE}/settings/model-provider-presets`, () => HttpResponse.json(presets)))
})

describe('model discovery in provider settings', () => {
  it('marks a preset fallback as unverified rather than a healthy remote result', async () => {
    server.use(
      http.get(`${BASE}/settings/model-providers/provider-1/models`, () =>
        HttpResponse.json({
          provider_id: 'provider-1',
          revision_id: 'revision-1',
          models: [{ id: 'BAAI/bge-m3', type: 'unknown' }],
          source: 'preset',
          is_fallback: true,
          fallback_reason: 'upstream_http_5xx',
          stale: false,
          fetched_at: null,
        }),
      ),
    )
    const user = userEvent.setup()
    render(<ProviderTab providers={[provider]} boundProviderIds={new Set()} onRefresh={vi.fn()} />)

    await user.click(screen.getByRole('button', { name: '发现模型' }))

    expect(await screen.findByRole('dialog', { name: '可用模型 · 硅基流动' })).toBeVisible()
    expect(screen.getByText('来源：静态预设（上游不可用）')).toBeVisible()
    expect(screen.getByText('列表仅供参考；选择或手动填写模型名后仍须完成真实连接测试。')).toBeVisible()
    expect(screen.getByText('BAAI/bge-m3')).toBeVisible()
    expect(screen.queryByText('远端模型列表已验证可用')).not.toBeInTheDocument()
  })

  it('shows a discovery error instead of replacing an authentication failure with presets', async () => {
    server.use(
      http.get(`${BASE}/settings/model-providers/provider-1/models`, () =>
        HttpResponse.json(
          { error: { code: 'MODEL_NOT_CONFIGURED', message: 'credential failure' } },
          { status: 422 },
        ),
      ),
    )
    const user = userEvent.setup()
    render(<ProviderTab providers={[provider]} boundProviderIds={new Set()} onRefresh={vi.fn()} />)

    await user.click(screen.getByRole('button', { name: '发现模型' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('模型发现失败')
    expect(screen.queryByText('来源：静态预设（上游不可用）')).not.toBeInTheDocument()
  })

  it('sends only target_id when the administrator chooses a local deployment template', async () => {
    let submitted: unknown = null
    server.use(
      http.post(`${BASE}/settings/model-providers`, async ({ request }) => {
        submitted = await request.json()
        return HttpResponse.json({
          ...provider,
          id: 'provider-local',
          name: '本地 Ollama',
          provider_type: 'openai_compatible',
          api_url: null,
          target_id: 'local-ollama',
          has_api_key: false,
          key_mask: '',
        }, { status: 201 })
      }),
    )
    const user = userEvent.setup()
    render(<ProviderTab providers={[]} boundProviderIds={new Set()} onRefresh={vi.fn()} />)

    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    await user.selectOptions(await screen.findByLabelText('服务商模板'), 'target:local-ollama')
    await user.click(screen.getByRole('button', { name: '保存' }))

    await waitFor(() => expect(submitted).toEqual({
      name: '本地 Ollama',
      provider_type: 'openai_compatible',
      target_id: 'local-ollama',
      api_key: '',
      enabled: true,
    }))
  })

  it('clears a local deployment target before returning to a manual public address', async () => {
    const user = userEvent.setup()
    render(<ProviderTab providers={[]} boundProviderIds={new Set()} onRefresh={vi.fn()} />)

    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    const templateSelect = await screen.findByLabelText('服务商模板')
    await user.selectOptions(templateSelect, 'target:local-ollama')
    expect(screen.getByText(/浏览器不会提交地址、端口或 IP/)).toBeVisible()

    await user.selectOptions(templateSelect, '')
    expect(screen.getByLabelText('API 地址')).toHaveValue('https://api.siliconflow.cn/v1')
    expect(screen.queryByText(/浏览器不会提交地址、端口或 IP/)).not.toBeInTheDocument()
  })
})
