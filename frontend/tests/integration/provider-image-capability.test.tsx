// 模块职责：前端自动化测试（frontend/tests/integration/provider-image-capability.test.tsx）。

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ProviderSetupDialog } from '@/features/settings/ProviderSetupDialog'
import type { ModelProviderDto, ModelProviderModelDto } from '@/lib/api'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'

function model(
  id: string,
  overrides: Partial<ModelProviderModelDto> = {},
): ModelProviderModelDto {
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
    supports_images: null,
    supports_documents: null,
    supports_tools: false,
    supports_structured_output: false,
    supports_temperature: true,
    available_for_subagents: false,
    capabilities: {},
    source: 'remote',
    ...overrides,
  }
}

function provider(models: ModelProviderModelDto[]): ModelProviderDto {
  return {
    id: 'provider-1',
    name: '硅基流动',
    provider_type: 'siliconflow',
    api_url: 'https://api.siliconflow.cn/v1',
    api_style: 'chat_completions' as const,
    enabled: true,
    has_api_key: true,
    key_mask: '****1234',
    connection_status: 'succeeded',
    last_connection_tested_at: '2026-07-14T00:00:00Z',
    header_names: [],
    header_masks: {},
    version: 1,
    created_at: '2026-07-14T00:00:00Z',
    updated_at: '2026-07-14T00:00:00Z',
    models,
  }
}

const imageModel = model('vision-chat', { supports_images: true })
const textModel = model('text-chat', { supports_images: false })

beforeEach(() => {
  server.use(
    http.post(`${BASE}/settings/model-providers/discover-models`, () =>
      HttpResponse.json({ status: 'success', models: [], truncated: false }),
    ),
  )
})

function renderDialog(providerDto: ReturnType<typeof provider>) {
  const onClose = vi.fn()
  const onSaved = vi.fn().mockResolvedValue(undefined)
  render(<ProviderSetupDialog provider={providerDto} onClose={onClose} onSaved={onSaved} />)
  return { onClose, onSaved }
}

describe('provider setup image capability', () => {
  it('saves a context-only edit without submitting price fields or changing hidden capabilities', async () => {
    const user = userEvent.setup()
    const configured = model('vision-chat', {
      supports_images: true, supports_tools: true, supports_structured_output: true,
      supports_temperature: false, input_price: '2.5', output_price: '10',
      price_updated_at: '2026-10-13T00:00:00Z',
    })
    let payload: { models: Record<string, unknown>[] } | undefined
    server.use(http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
      payload = await request.json() as typeof payload
      return HttpResponse.json(provider([configured]))
    }))
    renderDialog(provider([configured]))
    fireEvent.change(screen.getByLabelText('上下文窗口'), { target: { value: '500000' } })
    await user.click(screen.getByRole('button', { name: '保存服务' }))
    await waitFor(() => expect(payload).toBeDefined())
    expect(payload?.models[0]).toMatchObject({
      context_window: 500000, max_output_tokens: 8192,
      supports_tools: true, supports_structured_output: true, supports_temperature: false,
    })
    for (const key of ['input_price', 'output_price', 'price_updated_at']) {
      expect(payload?.models[0]).not.toHaveProperty(key)
    }
  })

  it('offers every default thinking level and all four capability controls', async () => {
    const user = userEvent.setup()
    let payload: { models: Record<string, unknown>[] } | undefined
    server.use(http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
      payload = await request.json() as typeof payload
      return HttpResponse.json(provider([imageModel]))
    }))
    renderDialog(provider([imageModel]))
    const selector = screen.getByRole('combobox', { name: '默认思考级别' })
    expect(within(selector).getAllByRole('option').map((item) => item.textContent)).toEqual(['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'])
    const capabilities = screen.getByRole('group', { name: '模型能力' })
    expect(within(capabilities).getAllByRole('checkbox')).toHaveLength(4)
    for (const label of ['对话', '图像输入', '文档输入', '向量']) expect(within(capabilities).getByLabelText(label)).toBeVisible()
    await user.selectOptions(selector, 'max')
    fireEvent.change(screen.getByLabelText('最大输出 tokens'), { target: { value: '128000' } })
    await user.click(screen.getByRole('button', { name: '保存服务' }))
    await waitFor(() => expect(payload?.models[0]).toMatchObject({ default_thinking_level: 'max', supports_reasoning: true, max_output_tokens: 128000 }))
    expect(payload?.models[0].thinking_levels).toContain('max')
  })

  it('allows configuring an embedding-only model without triggering the chat image reminder', async () => {
    const user = userEvent.setup()
    let payload: { models: Record<string, unknown>[] } | undefined
    server.use(http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
      payload = await request.json() as typeof payload
      return HttpResponse.json(provider([model('bge-m3', { supports_chat: false, supports_embeddings: true })]))
    }))
    renderDialog(provider([model('bge-m3', { supports_chat: true, supports_embeddings: false, supports_images: null })]))
    const capabilities = screen.getByRole('group', { name: '模型能力' })
    await user.click(within(capabilities).getByLabelText('向量'))
    await user.click(within(capabilities).getByLabelText('对话'))

    const chosen = screen.getByRole('region', { name: '模型设置' })
    expect(within(chosen).getByText('纯向量')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '保存服务' }))
    await waitFor(() => expect(payload?.models[0]).toMatchObject({
      id: 'bge-m3',
      supports_chat: false,
      supports_embeddings: true,
    }))
    expect(screen.queryByText('所选聊天模型都没有声明图片能力')).not.toBeInTheDocument()
  })

  it('blocks saving when neither chat nor embeddings capability is enabled', async () => {
    const user = userEvent.setup()
    renderDialog(provider([model('empty-cap', { supports_chat: true, supports_embeddings: false })]))
    const capabilities = screen.getByRole('group', { name: '模型能力' })
    await user.click(within(capabilities).getByLabelText('对话'))
    await user.click(screen.getByRole('button', { name: '保存服务' }))
    expect(await screen.findByText('每个模型必须至少支持聊天或向量用途。')).toBeVisible()
  })

  it('labels the image capability of every model in both panes', () => {
    renderDialog(provider([imageModel, textModel]))

    const available = screen.getByRole('region', { name: '该服务的模型' })
    expect(within(available).getByText('可识别图片')).toBeVisible()
    expect(within(available).getByText('不支持图片')).toBeVisible()

    const chosen = screen.getByRole('region', { name: '模型设置' })
    expect(within(chosen).getByText('可识别图片')).toBeVisible()
    expect(within(chosen).getByText('不支持图片')).toBeVisible()
  })

  it('reminds before saving when no chat model declares image capability', async () => {
    const user = userEvent.setup()
    let updated = false
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, () => {
        updated = true
        return HttpResponse.json(provider([textModel]))
      }),
    )
    renderDialog(provider([textModel]))

    await user.click(screen.getByRole('button', { name: '保存服务' }))

    expect(await screen.findByText('所选聊天模型都没有声明图片能力')).toBeVisible()
    await user.click(screen.getByRole('button', { name: '返回' }))
    await waitFor(() => expect(screen.queryByText('所选聊天模型都没有声明图片能力')).not.toBeInTheDocument())
    expect(updated).toBe(false)
  })

  it('saves after the reminder is confirmed', async () => {
    const user = userEvent.setup()
    let payload: { models?: Array<{ id: string }> } | null = null
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
        payload = (await request.json()) as { models?: Array<{ id: string }> }
        return HttpResponse.json(provider([textModel]))
      }),
    )
    const { onSaved } = renderDialog(provider([textModel]))

    await user.click(screen.getByRole('button', { name: '保存服务' }))
    await user.click(await screen.findByRole('button', { name: '仍然保存' }))

    await waitFor(() => expect(payload?.models?.map((item) => item.id)).toEqual(['text-chat']))
    expect(onSaved).toHaveBeenCalled()
  })

  it('saves without any reminder when a chat model accepts images', async () => {
    const user = userEvent.setup()
    let updated = false
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, () => {
        updated = true
        return HttpResponse.json(provider([imageModel]))
      }),
    )
    renderDialog(provider([imageModel]))

    await user.click(screen.getByRole('button', { name: '保存服务' }))

    await waitFor(() => expect(updated).toBe(true))
    expect(screen.queryByText('所选聊天模型都没有声明图片能力')).not.toBeInTheDocument()
  })

  it('warns and requires confirmation before saving when editing breaks an active binding', async () => {
    const user = userEvent.setup()
    let updated = false
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, () => {
        updated = true
        return HttpResponse.json(provider([model('vision-chat', { supports_images: false })]))
      }),
    )
    render(
      <ProviderSetupDialog
        provider={provider([imageModel])}
        activeBindings={[{
          purpose: 'question_review',
          modelName: 'vision-chat',
          enabled: true,
          status: 'active',
        }]}
        onClose={vi.fn()}
        onSaved={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    const capabilities = screen.getByRole('group', { name: '模型能力' })
    await user.click(within(capabilities).getByLabelText('图像输入'))

    expect(screen.getByText(/当前修改会影响以下已绑定用途/)).toBeVisible()
    expect(screen.getByText(/审核模型（vision-chat）：未声明或已取消「图像输入」能力/)).toBeVisible()

    await user.click(screen.getByRole('button', { name: '保存服务' }))
    expect(await screen.findByText('保存将导致部分已绑定用途不可用')).toBeVisible()
    expect(updated).toBe(false)

    await user.click(screen.getByRole('button', { name: '仍然保存' }))
    await waitFor(() => expect(updated).toBe(true))
  })

  it('probes a new provider draft before saving without persisting anything', async () => {
    const user = userEvent.setup()
    let probePayload: Record<string, unknown> | null = null
    let created = false
    server.use(
      http.post(`${BASE}/settings/model-providers/probe`, async ({ request }) => {
        probePayload = await request.json() as Record<string, unknown>
        return HttpResponse.json({
          probe_kind: 'chat',
          status: 'success',
          latency_ms: 88,
          tested_at: '2026-07-14T00:00:00Z',
          expected_dimension: 1024,
          response_dimension: null,
          response_model: 'qwen-vl-max',
          failure_reason: null,
        })
      }),
      http.post(`${BASE}/settings/model-providers`, () => {
        created = true
        return HttpResponse.json(provider([imageModel]), { status: 201 })
      }),
    )
    render(<ProviderSetupDialog provider={null} onClose={vi.fn()} onSaved={vi.fn().mockResolvedValue(undefined)} />)

    await user.type(screen.getByLabelText('名称'), '新聚合网关')
    await user.type(screen.getByLabelText(/^接口地址/), 'https://api.example.com/v1')
    await user.type(screen.getByLabelText(/^API Key/), 'sk-draft-probe-key-123')
    await user.type(screen.getByPlaceholderText('输入模型 ID'), 'qwen-vl-max')
    await user.click(screen.getByRole('button', { name: '添加' }))

    const probeBtn = screen.getByRole('button', { name: '测试草稿连接' })
    expect(probeBtn).toBeEnabled()
    await user.click(probeBtn)

    expect(await screen.findByText('草稿连接成功 · chat · 88 ms · qwen-vl-max')).toBeVisible()
    expect(probePayload).toMatchObject({
      api_url: 'https://api.example.com/v1',
      api_key: 'sk-draft-probe-key-123',
      model_name: 'qwen-vl-max',
      probe_kind: 'chat',
      api_style: 'chat_completions',
    })
    expect(created).toBe(false)
  })
})
