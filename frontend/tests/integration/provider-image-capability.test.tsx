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

function chosenModels() {
  return within(screen.getByRole('region', { name: '模型设置' }))
}

async function openModelOverrides(user: ReturnType<typeof userEvent.setup>, id: string) {
  await user.click(chosenModels().getByRole('button', { name: id }))
  const chosen = chosenModels()
  expect(chosen.getByLabelText('上下文窗口')).not.toBeVisible()
  expect(chosen.getByLabelText('默认思考级别')).not.toBeVisible()
  await user.click(chosen.getByText('高级覆盖'))
}

describe('provider setup image capability', () => {
  it('fills a new service from a preset and keeps custom endpoint editing available', async () => {
    const user = userEvent.setup()
    const view = render(<ProviderSetupDialog provider={null} onClose={vi.fn()} onSaved={vi.fn()} />)

    const preset = screen.getByRole('combobox', { name: '服务商预设' })
    expect(within(preset).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'OpenAI', 'Anthropic', 'Google Gemini', 'DeepSeek', '阿里云百炼 / Qwen', 'OpenRouter', '本地 Ollama', '自定义端点',
    ])
    await user.selectOptions(preset, 'openai')
    expect(screen.getByLabelText('名称')).toHaveValue('OpenAI')
    expect(screen.getByLabelText(/^接口地址/)).toHaveValue('https://api.openai.com/v1')
    expect(screen.getByLabelText(/^接口格式/)).toHaveValue('responses')

    await user.type(screen.getByLabelText(/^API Key/), 'draft-key')
    await user.selectOptions(preset, 'ollama')
    expect(screen.getByLabelText(/^接口地址/)).toHaveValue('http://localhost:11434/v1')
    expect(screen.getByLabelText(/^接口格式/)).toHaveValue('chat_completions')
    expect(screen.getByLabelText(/^API Key/)).toHaveValue('*'.repeat('draft-key'.length))

    await user.selectOptions(preset, 'custom')
    await user.clear(screen.getByLabelText(/^接口地址/))
    await user.type(screen.getByLabelText(/^接口地址/), 'https://example.invalid/v1')
    expect(screen.getByLabelText(/^接口地址/)).toHaveValue('https://example.invalid/v1')

    view.unmount()
    renderDialog(provider([imageModel]))
    expect(screen.queryByRole('combobox', { name: '服务商预设' })).not.toBeInTheDocument()
  })

  it('retains and masks a draft key, then reuses it only after explicit model discovery', async () => {
    const user = userEvent.setup()
    const discovered = vi.fn()
    server.use(http.post(BASE + '/settings/model-providers/discover-models', async ({ request }) => {
      discovered(await request.json())
      return HttpResponse.json({ status: 'success', models: [], truncated: false })
    }))
    render(<ProviderSetupDialog onClose={vi.fn()} onSaved={vi.fn()} />)
    await user.selectOptions(screen.getByLabelText('服务商预设'), 'openai')
    const key = screen.getByLabelText(/^API Key/)
    await user.type(key, 'first-test-key')
    await user.click(screen.getByRole('button', { name: '高级设置' }))
    await user.click(screen.getByRole('button', { name: /添加请求头/ }))
    await user.type(screen.getByPlaceholderText('X-Client-Name'), 'X-Tenant')
    await user.type(screen.getByPlaceholderText('请求头值'), 'first-header')
    await user.click(screen.getByRole('button', { name: '关闭' }))
    const url = 'https://other.example/v1'
    fireEvent.change(screen.getByLabelText(/^接口地址/), { target: { value: url } })
    expect(screen.getByLabelText('服务商预设')).toHaveValue('custom')
    expect(key).toHaveValue('*'.repeat('first-test-key'.length))
    expect(discovered).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: '高级设置' }))
    expect(screen.getByPlaceholderText('请求头值')).toHaveValue('')
    await user.type(screen.getByPlaceholderText('请求头值'), 'second-header')
    await user.click(screen.getByRole('button', { name: '关闭' }))
    await user.click(screen.getByRole('button', { name: '获取列表' }))
    await waitFor(() => expect(discovered).toHaveBeenCalledWith(expect.objectContaining({
      api_url: url, api_key: 'first-test-key', headers: { 'X-Tenant': 'second-header' }, confirm_reuse_api_key: true,
    })))
    for (const [body] of discovered.mock.calls) {
      if (body.api_url === url) {
        expect(JSON.stringify(body)).not.toContain('*')
        expect(JSON.stringify(body)).not.toContain('first-header')
      }
    }
  })

  it('retains a saved key behind a mask and explicitly confirms reuse at a replacement endpoint', async () => {
    const user = userEvent.setup()
    const url = 'https://replacement.example/v1'
    const discovered = vi.fn()
    const probed = vi.fn()
    const saved = vi.fn()
    const initial = {
      ...provider([imageModel]),
      header_names: ['X-Tenant'], header_masks: { 'X-Tenant': '****old' },
    }
    server.use(
      http.post(BASE + '/settings/model-providers/discover-models', async ({ request }) => {
        discovered(await request.json())
        return HttpResponse.json({ status: 'success', models: [], truncated: false })
      }),
      http.post(BASE + '/settings/model-providers/probe', async ({ request }) => {
        probed(await request.json())
        return HttpResponse.json({ status: 'success', probe_kind: 'chat', latency_ms: 5, response_model: 'vision-chat' })
      }),
      http.patch(BASE + '/settings/model-providers/provider-1', async ({ request }) => {
        saved(await request.json())
        return HttpResponse.json({ ...initial, api_url: url, version: 2 })
      }),
    )
    renderDialog(initial)
    fireEvent.change(screen.getByLabelText(/^接口地址/), { target: { value: url } })
    const key = screen.getByLabelText(/^API Key/)
    expect(key).toHaveValue('')
    expect(key).toHaveAttribute('placeholder', '********')
    expect(discovered).not.toHaveBeenCalled()
    const probe = screen.getByRole('button', { name: '测试草稿连接' })
    expect(probe).toBeDisabled()
    expect(screen.getByText(/重新填写或移除已保存的自定义请求头/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: '保存服务' }))
    expect(probed).not.toHaveBeenCalled()
    expect(saved).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: '高级设置' }))
    const header = screen.getByPlaceholderText('已保存（留空保持原值）')
    expect(header).toHaveValue('')
    await user.type(header, 'replacement-header')
    await user.click(screen.getByRole('button', { name: '关闭' }))
    const fresh = { api_url: url, headers: { 'X-Tenant': 'replacement-header' }, confirm_reuse_api_key: true }
    await user.click(screen.getByRole('button', { name: '刷新列表' }))
    await waitFor(() => expect(discovered).toHaveBeenCalledWith(expect.objectContaining(fresh)))
    await user.click(probe)
    await waitFor(() => expect(probed).toHaveBeenCalledWith(expect.objectContaining(fresh)))
    const save = screen.getByRole('button', { name: '保存服务' })
    await waitFor(() => expect(save).toBeEnabled())
    await user.click(save)
    await waitFor(() => expect(saved).toHaveBeenCalledWith(expect.objectContaining({ ...fresh, version: 1 })))
    for (const calls of [discovered.mock.calls, probed.mock.calls, saved.mock.calls]) {
      for (const [body] of calls) {
        if (body.api_url === url) expect(JSON.stringify(body)).not.toContain('*')
      }
    }
  })

  it('uses resolved defaults in remote and custom rows, then restores each model’s token defaults', async () => {
    const user = userEvent.setup()
    server.use(http.post(`${BASE}/settings/model-providers/discover-models`, () => HttpResponse.json({
      status: 'success',
      models: [{ ...model('gemini-4-argon'), context_window: null, max_output_tokens: null }],
      truncated: false,
    })))
    renderDialog(provider([]))

    const available = within(screen.getByRole('region', { name: '该服务的模型' }))
    await user.click(await available.findByRole('checkbox', { name: /gemini-4-argon/ }))
    await user.type(screen.getByPlaceholderText('输入模型 ID'), 'my-gateway-chat')
    await user.click(screen.getByRole('button', { name: '添加' }))
    const chosen = chosenModels()
    expect(chosen.getAllByText('多模态视觉')).toHaveLength(2)
    expect(chosen.getByText('1M / 128K')).toBeVisible()
    expect(chosen.queryByLabelText('上下文窗口')).not.toBeInTheDocument()

    await openModelOverrides(user, 'gemini-4-argon')
    expect(chosen.getByLabelText('上下文窗口')).toHaveValue(1_000_000)
    expect(chosen.getByLabelText('最大输出 tokens')).toHaveValue(65_536)
    await user.click(chosen.getByRole('button', { name: '统一 1M / 128K' }))
    expect(chosen.getByLabelText('最大输出 tokens')).toHaveValue(128_000)
    await user.click(chosen.getByRole('button', { name: '恢复默认参数' }))
    expect(chosen.getByLabelText('最大输出 tokens')).toHaveValue(65_536)
  })

  it('requires an integer within the server range for both model token limits', async () => {
    const user = userEvent.setup()
    renderDialog(provider([imageModel]))
    await openModelOverrides(user, 'vision-chat')
    const save = screen.getByRole('button', { name: '保存服务' })
    const context = screen.getByLabelText('上下文窗口')
    const output = screen.getByLabelText('最大输出 tokens')
    fireEvent.change(context, { target: { value: '1000001' } })
    expect(save).toBeDisabled()
    fireEvent.change(context, { target: { value: '1000000' } })
    fireEvent.change(output, { target: { value: '1.5' } })
    expect(save).toBeDisabled()
    fireEvent.change(output, { target: { value: '0' } })
    expect(save).toBeDisabled()
    fireEvent.change(output, { target: { value: '1' } })
    expect(save).toBeEnabled()
  })

  it('saves a context-only edit without changing hidden capabilities', async () => {
    const user = userEvent.setup()
    const configured = model('vision-chat', {
      supports_images: true, supports_documents: true, supports_tools: true, supports_structured_output: true,
      supports_temperature: false,
    })
    let payload: { models: Record<string, unknown>[] } | undefined
    server.use(http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
      payload = await request.json() as typeof payload
      return HttpResponse.json(provider([configured]))
    }))
    renderDialog(provider([configured]))
    expect(screen.queryByLabelText('上下文窗口')).not.toBeInTheDocument()
    await openModelOverrides(user, 'vision-chat')
    fireEvent.change(screen.getByLabelText('上下文窗口'), { target: { value: '500000' } })
    await user.click(screen.getByRole('button', { name: '保存服务' }))
    await waitFor(() => expect(payload).toBeDefined())
    expect(payload?.models[0]).toMatchObject({
      context_window: 500000, max_output_tokens: 8192,
      supports_images: true, supports_documents: true, supports_tools: true, supports_structured_output: true, supports_temperature: false,
    })
  })

  it('offers every default thinking level in the collapsed model overrides', async () => {
    const user = userEvent.setup()
    let payload: { models: Record<string, unknown>[] } | undefined
    server.use(http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
      payload = await request.json() as typeof payload
      return HttpResponse.json(provider([imageModel]))
    }))
    renderDialog(provider([imageModel]))
    await openModelOverrides(user, 'vision-chat')
    const selector = screen.getByRole('combobox', { name: '默认思考级别' })
    expect(within(selector).getAllByRole('option').map((item) => (item as HTMLOptionElement).value)).toEqual(['', 'off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'])
    await user.selectOptions(selector, 'max')
    fireEvent.change(screen.getByLabelText('最大输出 tokens'), { target: { value: '128000' } })
    await user.click(screen.getByRole('button', { name: '保存服务' }))
    await waitFor(() => expect(payload?.models[0]).toMatchObject({ default_thinking_level: 'max', supports_reasoning: true, max_output_tokens: 128000 }))
    expect(payload?.models[0].thinking_levels).toContain('max')
  })

  it('offers exactly three mutually exclusive model types and saves vector capability without a chat image reminder', async () => {
    const user = userEvent.setup()
    let payload: { models: Record<string, unknown>[] } | undefined
    server.use(http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
      payload = await request.json() as typeof payload
      return HttpResponse.json(provider([model('bge-m3', { supports_chat: false, supports_embeddings: true })]))
    }))
    renderDialog(provider([model('bge-m3', { supports_images: true, supports_documents: true })]))
    await user.click(chosenModels().getByRole('button', { name: 'bge-m3' }))
    const capabilities = within(screen.getByRole('group', { name: '模型能力' }))
    const choices = ['多模态视觉', '纯文本', '向量']
    expect(capabilities.getAllByRole('radio')).toHaveLength(3)
    expect(capabilities.getByRole('radio', { name: '多模态视觉' })).toBeChecked()
    expect(capabilities.queryByRole('checkbox')).not.toBeInTheDocument()
    for (const label of ['纯文本', '多模态视觉', '向量']) {
      const selection = capabilities.getByRole('radio', { name: label })
      await user.click(selection)
      expect(selection).toBeChecked()
      for (const other of choices.filter((name) => name !== label)) {
        expect(capabilities.getByRole('radio', { name: other })).not.toBeChecked()
      }
    }

    await user.click(screen.getByRole('button', { name: '保存服务' }))
    await waitFor(() => expect(payload?.models[0]).toMatchObject({
      id: 'bge-m3',
      supports_chat: false,
      supports_embeddings: true,
      supports_images: false,
      supports_documents: true,
    }))
    expect(screen.queryByText('所选聊天模型都没有声明图片能力')).not.toBeInTheDocument()
  })

  it('blocks saving when neither chat nor embeddings capability is enabled', async () => {
    const user = userEvent.setup()
    renderDialog(provider([model('empty-cap', { supports_chat: false, supports_embeddings: false })]))
    await user.click(chosenModels().getByRole('button', { name: 'empty-cap' }))
    expect(screen.getByText(/有模型未声明对话或向量能力/)).toHaveAttribute('role', 'alert')
    const save = screen.getByRole('button', { name: '保存服务' })
    expect(save).toBeDisabled()
    await user.click(screen.getByRole('radio', { name: '多模态视觉' }))
    expect(save).toBeEnabled()
  })

  it('labels the image capability of every model in both panes', () => {
    renderDialog(provider([imageModel, textModel]))

    const available = screen.getByRole('region', { name: '该服务的模型' })
    expect(within(available).getByText('多模态视觉')).toBeVisible()
    expect(within(available).getByText('纯文本')).toBeVisible()

    const chosen = screen.getByRole('region', { name: '模型设置' })
    expect(within(chosen).getByText('多模态视觉')).toBeVisible()
    expect(within(chosen).getByText('纯文本')).toBeVisible()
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

    expect(await screen.findByText(/所选聊天模型都没有声明图片能力/)).toBeVisible()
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
        }, {
          purpose: 'question_extract_vision',
          modelName: 'vision-chat',
          enabled: true,
          status: 'active',
          role: 'fallback',
        }]}
        onClose={vi.fn()}
        onSaved={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    await user.click(chosenModels().getByRole('button', { name: 'vision-chat' }))
    const capabilities = screen.getByRole('group', { name: '模型能力' })
    await user.click(within(capabilities).getByRole('radio', { name: '纯文本' }))

    expect(screen.getByText(/当前修改会影响以下已绑定用途/)).toBeVisible()
    expect(screen.getByText(/一次审核模型（vision-chat）：.*图像输入/)).toBeVisible()
    expect(screen.getByText(/视觉识别模型（vision-chat · 备用模型）：.*图像输入/)).toBeVisible()

    await user.click(screen.getByRole('button', { name: '保存服务' }))
    expect(await screen.findByText('保存将影响部分用途的主模型与备用降级')).toBeVisible()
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

  it('exposes thinking ceiling outside advanced overrides and keeps levels downward-compatible', async () => {
    const user = userEvent.setup()
    const saveMock = vi.fn<(payload: { models?: Array<Record<string, unknown>> }) => void>()
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
        saveMock(await request.json() as { models?: Array<Record<string, unknown>> })
        return HttpResponse.json(provider([imageModel]))
      }),
    )
    renderDialog(provider([imageModel]))

    await user.click(chosenModels().getByRole('button', { name: 'vision-chat' }))
    const chosen = chosenModels()
    const ceiling = chosen.getByLabelText('思考强度上限')
    expect(ceiling).toBeVisible()
    expect(ceiling).toHaveValue('off')
    expect(chosen.getByLabelText('默认思考级别')).not.toBeVisible()

    await user.selectOptions(ceiling, 'high')
    expect(chosen.getByText(/支持 off \/ minimal \/ low \/ medium \/ high/)).toBeVisible()

    await user.click(chosen.getByText('高级覆盖'))
    const defaultSelect = chosen.getByLabelText('默认思考级别')
    await user.selectOptions(defaultSelect, 'high')
    expect(defaultSelect).toHaveValue('high')

    await user.selectOptions(ceiling, 'medium')
    expect(defaultSelect).toHaveValue('medium')
    expect(chosen.getByText(/支持 off \/ minimal \/ low \/ medium（从 medium 向下兼容）/)).toBeVisible()

    await user.click(screen.getByRole('button', { name: '保存服务' }))
    await waitFor(() => expect(saveMock).toHaveBeenCalledOnce())
    expect(saveMock.mock.calls[0]?.[0].models?.[0]).toMatchObject({
      id: 'vision-chat',
      supports_reasoning: true,
      thinking_levels: ['off', 'minimal', 'low', 'medium'],
      default_thinking_level: 'medium',
    })
  })

  it('populates family reasoning defaults when discovered /models omits reasoning metadata', async () => {
    const user = userEvent.setup()
    const saveMock = vi.fn<(payload: { models?: Array<Record<string, unknown>> }) => void>()
    server.use(
      http.post(`${BASE}/settings/model-providers/discover-models`, () => HttpResponse.json({
        status: 'success',
        models: [{
          id: 'codex-aeon/gpt-6.2-astra',
          display_name: 'codex-aeon/gpt-6.2-astra',
          context_window: null,
          max_output_tokens: null,
          thinking_levels: null,
          default_thinking_level: null,
          supports_reasoning: null,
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
        }],
        truncated: false,
      })),
      http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
        saveMock(await request.json() as { models?: Array<Record<string, unknown>> })
        return HttpResponse.json(provider([]))
      }),
    )
    renderDialog(provider([]))

    const available = within(screen.getByRole('region', { name: '该服务的模型' }))
    await user.click(await available.findByRole('checkbox', { name: /codex-aeon\/gpt-6.2-astra/ }))

    await user.click(chosenModels().getByRole('button', { name: 'codex-aeon/gpt-6.2-astra' }))
    expect(chosenModels().getByLabelText('思考强度上限')).toHaveValue('xhigh')

    await user.click(screen.getByRole('button', { name: '保存服务' }))
    await waitFor(() => expect(saveMock).toHaveBeenCalledOnce())
    expect(saveMock.mock.calls[0]?.[0].models?.[0]).toMatchObject({
      id: 'codex-aeon/gpt-6.2-astra',
      supports_reasoning: true,
      thinking_levels: ['off', 'minimal', 'low', 'medium', 'high', 'xhigh'],
      default_thinking_level: null,
    })
  })
})
