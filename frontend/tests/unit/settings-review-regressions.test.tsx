// 模块职责：前端自动化测试（frontend/tests/unit/settings-review-regressions.test.tsx）。
//
// 覆盖复审中识别的回归场景：分配槽位备用不可用提示、备用弹窗无效候选项禁止提交、
// 服务商主/备影响文案区分及脏关闭保护。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { AssignmentPanel } from '@/features/settings/AssignmentPanel'
import { FallbackDialog } from '@/features/settings/FallbackDialog'
import { ProviderSetupDialog } from '@/features/settings/ProviderSetupDialog'
import { ProviderTab, type ProviderBindingUsage } from '@/features/settings/ProviderTab'
import type { ModelBindingDto, ModelBindingPurposeDto, ModelProviderDto, ModelProviderModelDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'

function makeModel(id: string, overrides: Partial<ModelProviderModelDto> = {}): ModelProviderModelDto {
  return {
    id,
    display_name: id,
    alias: null,
    context_window: 128000,
    max_output_tokens: 8192,
    thinking_levels: ['off'],
    default_thinking_level: 'off',
    supports_reasoning: false,
    supports_chat: true,
    supports_embeddings: false,
    supports_images: true,
    supports_documents: null,
    supports_tools: false,
    supports_structured_output: false,
    supports_temperature: true,
    available_for_subagents: false,
    capabilities: {},
    source: 'custom',
    ...overrides,
  }
}

function makeProvider(id: string, name: string, overrides: Partial<ModelProviderDto> = {}): ModelProviderDto {
  return {
    id,
    name,
    provider_type: 'custom',
    api_url: 'https://api.example.com/v1',
    api_style: 'chat_completions',
    enabled: true,
    has_api_key: true,
    key_mask: '****1234',
    connection_status: 'success',
    last_connection_tested_at: '2026-12-08T00:00:00Z',
    header_names: [],
    header_masks: {},
    version: 1,
    created_at: '2026-12-08T00:00:00Z',
    updated_at: '2026-12-08T00:00:00Z',
    models: [makeModel('vision-main')],
    ...overrides,
  }
}

function makeBinding(overrides: Partial<ModelBindingDto> = {}): ModelBindingDto {
  return {
    id: 'binding-1',
    purpose: 'question_extract_vision',
    provider_id: 'provider-primary',
    model_name: 'vision-main',
    parameters: {
      temperature: 0,
      top_p: 1,
      max_output_tokens: 4096,
      timeout_seconds: 60,
      max_attempts: 1,
      max_input_chars: 20000,
      response_format: 'json_object',
      prompt_version: 'split-v1',
      api_path: '/chat/completions',
    },
    config_version: 1,
    status: 'active',
    namespace_state: 'trusted',
    enabled: true,
    created_at: '2026-12-08T00:00:00Z',
    updated_at: '2026-12-08T00:00:00Z',
    ...overrides,
  }
}

describe('模型设置复审回归用例', () => {
  it('视觉角色在备用服务商停用时展示「备用不可用」徽标', () => {
    const primary = makeProvider('provider-primary', '主服务商', { models: [makeModel('vision-main')] })
    const disabledBackup = makeProvider('provider-backup', '备用服务商', {
      enabled: false,
      models: [makeModel('vision-backup')],
    })
    const binding = makeBinding({
      fallback: {
        binding_id: 'binding-1',
        provider_id: 'provider-backup',
        provider_name: '备用服务商',
        model_name: 'vision-backup',
        approved_at: '2026-12-08T00:00:00Z',
      },
    })
    const purposeDto: ModelBindingPurposeDto = {
      purpose: 'question_extract_vision',
      active: binding,
      ready: null,
      draft: null,
      versions: [binding],
      latest_rebuild: null,
    }

    render(
      <AssignmentPanel purposes={[purposeDto]} providers={[primary, disabledBackup]} onRefresh={vi.fn()} />,
    )

    expect(screen.getByText('备用不可用 · vision-backup')).toBeVisible()
  })

  it('备用弹窗在当前备用已失效且下拉显示为空时禁止提交旧 ID', async () => {
    const primary = makeProvider('provider-primary', '主服务商', { models: [makeModel('vision-main')] })
    const disabledBackup = makeProvider('provider-backup', '停用备用商', {
      enabled: false,
      models: [makeModel('vision-backup')],
    })
    const binding = makeBinding()

    server.use(
      http.get(`${BASE}/settings/model-bindings/binding-1/fallback`, () =>
        HttpResponse.json({
          binding_id: 'binding-1',
          provider_id: 'provider-backup',
          provider_name: '停用备用商',
          model_name: 'vision-backup',
          approved_at: '2026-12-08T00:00:00Z',
        }),
      ),
    )

    render(
      <FallbackDialog
        binding={binding}
        providers={[primary, disabledBackup]}
        requiresImages
        onClose={vi.fn()}
      />,
    )

    expect(await screen.findByText(/当前不可用，运行时将跳过/)).toBeVisible()
    expect(screen.getByRole('button', { name: '保存备用模型' })).toBeDisabled()
  })

  it('服务商编辑弹窗区分仅影响备用模型的提示文案并在有未保存修改时保护关闭', async () => {
    const user = userEvent.setup()
    const onClose = vi.fn()
    const provider = makeProvider('provider-backup', '备用服务商', {
      models: [makeModel('backup-chat', { supports_images: true }), makeModel('other-chat', { supports_images: true })],
    })

    server.use(
      http.post(`${BASE}/settings/model-providers/discover-models`, () =>
        HttpResponse.json({ status: 'success', latency_ms: 10, fetched_at: '2026-12-08T00:00:00Z', models: [], truncated: false }),
      ),
    )

    render(
      <ProviderSetupDialog
        provider={provider}
        activeBindings={[
          { purpose: 'question_extract_vision', modelName: 'backup-chat', enabled: true, status: 'active', role: 'fallback' },
        ]}
        onClose={onClose}
        onSaved={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    // 移除被作为备用引用的模型：应提示失去自动降级能力而非主模型不可用。
    await user.click(screen.getByRole('button', { name: '删除模型 backup-chat' }))
    expect(await screen.findByText(/失去自动降级能力，不影响主模型/)).toBeVisible()
    expect(screen.getByText(/backup-chat · 备用模型/)).toBeVisible()

    // 有未保存修改时点击取消应弹出放弃修改确认框，而不是直接关闭。
    await user.click(screen.getByRole('button', { name: '取消' }))
    expect(await screen.findByText('放弃未保存的修改？')).toBeVisible()
    expect(onClose).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: '放弃修改并关闭' }))
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })

  it('停用服务商若仅被生效配置作为备用引用，删除提示不误称为历史配置', () => {
    const provider = makeProvider('provider-backup', '仅作备用的服务商', { enabled: false })
    const usageMap = new Map<string, ProviderBindingUsage>([
      [
        provider.id,
        {
          protectedPurposes: [],
          historicalPurposes: [],
          primaryPurposes: [],
          fallbackPurposes: ['question_extract_vision'],
          activeFallbackPurposes: ['question_extract_vision'],
          allPurposes: ['question_extract_vision'],
          activeBindings: [
            { purpose: 'question_extract_vision', modelName: 'vision-main', enabled: true, status: 'active', role: 'fallback' },
          ],
        },
      ],
    ])

    render(
      <ProviderTab
        providers={[provider]}
        boundProviderIds={new Set([provider.id])}
        protectedProviderIds={new Set()}
        providerBindings={usageMap}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    expect(screen.getByText(/删除前需先清理备用模型引用：视觉识别模型/)).toBeVisible()
    expect(screen.queryByText(/均为未生效配置/)).not.toBeInTheDocument()
  })

  it('服务商列表使用横向多列等高卡片网格排版并展示端点与凭证面板', () => {
    const p1 = makeProvider('provider-1', '本地硅基流动')
    const p2 = makeProvider('provider-2', '网关代理服务', { api_url: 'http://localhost:52540/v1' })

    render(
      <ProviderTab
        providers={[p1, p2]}
        boundProviderIds={new Set()}
        protectedProviderIds={new Set()}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    const grid = screen.getByTestId('provider-card-grid')
    expect(grid.className).toContain('grid')
    expect(grid.className).toContain('md:grid-cols-2')
    expect(grid.querySelectorAll('article')).toHaveLength(2)
    expect(screen.getByText('本地硅基流动')).toBeVisible()
    expect(screen.getByText('网关代理服务')).toBeVisible()
    expect(screen.getByText('http://localhost:52540/v1')).toBeVisible()
  })
})

