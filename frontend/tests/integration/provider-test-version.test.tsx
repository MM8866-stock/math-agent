// 模块职责：前端自动化测试（frontend/tests/integration/provider-test-version.test.tsx）。
//
// 覆盖模型配置的版本一致性：成功/失败测试可能写入新版本，冲突意味着本地版本已过期，
// 对话框必须用最新的版本继续测试与保存，列表页必须刷新，且不能被过期版本拖进假成功或假失败。

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ProviderSetupDialog } from '@/features/settings/ProviderSetupDialog'
import { ProviderTab } from '@/features/settings/ProviderTab'
import type { ModelProviderDto, ModelProviderModelDto } from '@/lib/api'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'

const successTest = {
  status: 'success',
  latency_ms: 342,
  tested_at: '2026-07-14T00:00:00Z',
  version: 5,
  probe_kind: 'chat',
  purpose: 'question_extract_vision',
  model_name: 'vision-chat',
  failure_reason: null,
}

function model(id: string, overrides: Partial<ModelProviderModelDto> = {}): ModelProviderModelDto {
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

function provider(overrides: Partial<ModelProviderDto> = {}): ModelProviderDto {
  return {
    id: 'provider-1',
    name: '硅基流动',
    provider_type: 'siliconflow',
    api_url: 'https://api.siliconflow.cn/v1',
    api_style: 'chat_completions',
    enabled: true,
    has_api_key: true,
    key_mask: '****1234',
    connection_status: 'succeeded',
    last_connection_tested_at: '2026-07-14T00:00:00Z',
    header_names: [],
    header_masks: {},
    version: 2,
    created_at: '2026-07-14T00:00:00Z',
    updated_at: '2026-07-14T00:00:00Z',
    models: [model('vision-chat')],
    ...overrides,
  }
}

function providerTab(providerDto: ModelProviderDto, onRefresh: () => Promise<void>) {
  return (
    <ProviderTab
      providers={[providerDto]}
      boundProviderIds={new Set()}
      protectedProviderIds={new Set()}
      onRefresh={onRefresh}
    />
  )
}

function renderDialog(providerDto: ModelProviderDto) {
  const onClose = vi.fn()
  const onSaved = vi.fn().mockResolvedValue(undefined)
  render(<ProviderSetupDialog provider={providerDto} onClose={onClose} onSaved={onSaved} />)
  return { onClose, onSaved }
}

function deferred() {
  let resolve!: () => void
  const promise = new Promise<void>((settle) => {
    resolve = settle
  })
  return { promise, resolve }
}

beforeEach(() => {
  server.use(
    http.post(`${BASE}/settings/model-providers/discover-models`, () =>
      HttpResponse.json({ status: 'success', models: [], truncated: false }),
    ),
  )
})

describe('provider list connection tests', () => {
  it('refreshes after a failed test so the next test uses the stored version', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-1/test`, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(
          {
            error: {
              code: 'BINDING_FAILED',
              message: 'Model provider connection test failed',
              details: {
                status: 'failed',
                version: 3,
                tested_at: '2026-07-14T00:00:00Z',
                probe_kind: 'chat',
                purpose: null,
                model_name: 'vision-chat',
                failure_reason: 'timeout',
              },
            },
          },
          { status: 422 },
        )
      }),
    )
    const user = userEvent.setup()
    const onRefresh = vi.fn().mockResolvedValue(undefined)
    const view = render(providerTab(provider(), onRefresh))

    await user.click(screen.getByRole('button', { name: '测试连接' }))

    expect(await screen.findByText('请求超时，请确认服务可达或稍后重试。')).toBeVisible()
    await waitFor(() => expect(onRefresh).toHaveBeenCalledTimes(1))

    // 刷新后的列表带着后端写入的新版本；再次测试必须用新版本，而不是继续用旧版本。
    view.rerender(providerTab(provider({ version: 3 }), onRefresh))
    await user.click(screen.getByRole('button', { name: '测试连接' }))

    await waitFor(() => expect(bodies).toEqual([{ version: 2 }, { version: 3 }]))
  })

  it('refreshes after a conflicting test and keeps the conflict explanation', async () => {
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-1/test`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'VERSION_CONFLICT',
              message: 'Model provider version conflict',
              details: { current_version: 9 },
            },
          },
          { status: 409 },
        ),
      ),
    )
    const user = userEvent.setup()
    const onRefresh = vi.fn().mockResolvedValue(undefined)
    render(providerTab(provider(), onRefresh))

    await user.click(screen.getByRole('button', { name: '测试连接' }))

    expect(await screen.findByText('配置已被其他管理员更新，列表已刷新，请重新操作。')).toBeVisible()
    await waitFor(() => expect(onRefresh).toHaveBeenCalledTimes(1))
  })

  it('keeps the test failure and warns when the refresh fails', async () => {
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-1/test`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'BINDING_FAILED',
              message: 'Model provider connection test failed',
              details: { status: 'failed', version: 3, failure_reason: 'http_404' },
            },
          },
          { status: 422 },
        ),
      ),
    )
    const user = userEvent.setup()
    const onRefresh = vi.fn().mockRejectedValue(new Error('refresh failed'))
    render(providerTab(provider(), onRefresh))

    await user.click(screen.getByRole('button', { name: '测试连接' }))

    expect(await screen.findByText('接口地址不存在（HTTP 404），请确认地址、路径与模型名。')).toBeVisible()
    expect(await screen.findByText('操作结果已返回，但配置列表刷新失败，请重新读取后再操作。')).toBeVisible()
    expect(screen.queryByText(/连接成功/)).not.toBeInTheDocument()
  })
})

describe('provider setup dialog version adoption', () => {
  it('saves with the version returned by a successful test and keeps the input', async () => {
    const testBodies: unknown[] = []
    let patchBody: { version?: number; name?: string } | null = null
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-1/test`, async ({ request }) => {
        testBodies.push(await request.json())
        return HttpResponse.json(successTest)
      }),
      http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
        patchBody = (await request.json()) as { version?: number; name?: string }
        return HttpResponse.json(provider({ name: '新名称', version: 6 }))
      }),
    )
    const user = userEvent.setup()
    const { onClose, onSaved } = renderDialog(provider())
    const name = screen.getByLabelText('名称')

    await user.click(screen.getByRole('button', { name: '测试已保存配置' }))

    expect(await screen.findByText(/连接成功/)).toBeVisible()
    expect(testBodies).toEqual([{ version: 2 }])
    expect(onSaved).toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('heading', { name: '编辑 AI 服务' })).toBeVisible()
    await user.clear(name)
    await user.type(name, '新名称')
    expect(screen.getByLabelText('名称')).toHaveValue('新名称')

    await user.click(screen.getByRole('button', { name: '保存服务' }))

    await waitFor(() => expect(patchBody).not.toBeNull())
    expect(patchBody).toEqual(expect.objectContaining({ version: 5, name: '新名称' }))
  })

  it('saves with the version from a failed test and keeps the input', async () => {
    let patchBody: { version?: number; name?: string } | null = null
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-1/test`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'BINDING_FAILED',
              message: 'Model provider connection test failed',
              details: {
                status: 'failed',
                version: 7,
                tested_at: '2026-07-14T00:00:00Z',
                probe_kind: 'chat',
                purpose: 'question_extract_vision',
                model_name: 'vision-chat',
                failure_reason: 'http_401',
              },
            },
          },
          { status: 422 },
        ),
      ),
      http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
        patchBody = (await request.json()) as { version?: number; name?: string }
        return HttpResponse.json(provider({ version: 8 }))
      }),
    )
    const user = userEvent.setup()
    const { onClose, onSaved } = renderDialog(provider())
    const name = screen.getByLabelText('名称')

    await user.click(screen.getByRole('button', { name: '测试已保存配置' }))

    expect(await screen.findByText('API Key 被拒绝（HTTP 401），请编辑服务并替换密钥。')).toBeVisible()
    expect(onSaved).toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
    await user.clear(name)
    await user.type(name, '保留的输入')
    expect(screen.getByLabelText('名称')).toHaveValue('保留的输入')

    await user.click(screen.getByRole('button', { name: '保存服务' }))

    await waitFor(() => expect(patchBody).not.toBeNull())
    expect(patchBody).toEqual(expect.objectContaining({ version: 7, name: '保留的输入' }))
  })

  it('adopts the version written by a failed save before the next save', async () => {
    const versions: Array<number | undefined> = []
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
        versions.push(((await request.json()) as { version?: number }).version)
        if (versions.length === 1) {
          return HttpResponse.json(
            {
              error: {
                code: 'BINDING_FAILED',
                message: 'Model provider connection test failed; changes were not applied',
                details: {
                  status: 'failed',
                  version: 9,
                  tested_at: '2026-07-14T00:00:00Z',
                  probe_kind: 'chat',
                  purpose: null,
                  model_name: null,
                  failure_reason: 'timeout',
                },
              },
            },
            { status: 422 },
          )
        }
        return HttpResponse.json(provider({ version: 10 }))
      }),
    )
    const user = userEvent.setup()
    const { onSaved } = renderDialog(provider())

    await user.click(screen.getByRole('button', { name: '保存服务' }))

    expect(await screen.findByText('请求超时，请确认服务可达或稍后重试。')).toBeVisible()
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))

    await user.click(screen.getByRole('button', { name: '保存服务' }))

    await waitFor(() => expect(versions).toHaveLength(2))
    expect(versions).toEqual([2, 9])
  })

  it('never retries a conflicting save with the server version', async () => {
    const bodies: Array<Record<string, unknown>> = []
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => {
        bodies.push((await request.json()) as Record<string, unknown>)
        return HttpResponse.json(
          {
            error: {
              code: 'VERSION_CONFLICT',
              message: 'Model provider version conflict',
              details: { current_version: 42 },
            },
          },
          { status: 409 },
        )
      }),
    )
    const user = userEvent.setup()
    const { onClose } = renderDialog(provider())
    const name = screen.getByLabelText('名称')
    await user.clear(name)
    await user.type(name, '冲突输入')

    await user.click(screen.getByRole('button', { name: '保存服务' }))

    expect(
      await screen.findByText('配置已被其他管理员更新。请关闭对话框刷新后重试，当前输入尚未丢失。'),
    ).toBeVisible()
    expect(bodies).toHaveLength(1)
    expect(bodies[0]).toEqual(expect.objectContaining({
      version: 2,
      name: '冲突输入',
      api_url: 'https://api.siliconflow.cn/v1',
      api_style: 'chat_completions',
      headers: {},
      models: provider().models,
    }))
    expect(onClose).not.toHaveBeenCalled()

    // 再点一次也必须用同一个版本重试，不能自动套用服务端的 current_version。
    await user.click(screen.getByRole('button', { name: '保存服务' }))

    await waitFor(() => expect(bodies).toHaveLength(2))
    // 第二次仍是同一个旧版本，不会自动套用服务端的 current_version。
    expect(bodies.map((body) => body.version)).toEqual([2, 2])
  })
})

describe('provider setup dialog mutual exclusion', () => {
  it('disables saving while a connection test runs', async () => {
    const gate = deferred()
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-1/test`, async () => {
        await gate.promise
        return HttpResponse.json(successTest)
      }),
    )
    const user = userEvent.setup()
    renderDialog(provider())

    await user.click(screen.getByRole('button', { name: '测试已保存配置' }))

    expect(screen.getByRole('button', { name: '测试中' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '保存服务' })).toBeDisabled()

    gate.resolve()

    await waitFor(() => expect(screen.getByRole('button', { name: '保存服务' })).toBeEnabled())
    expect(await screen.findByText(/连接成功/)).toBeVisible()
  })

  it('disables testing while saving', async () => {
    const gate = deferred()
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, async () => {
        await gate.promise
        return HttpResponse.json(provider({ version: 3 }))
      }),
    )
    const user = userEvent.setup()
    const { onClose } = renderDialog(provider())

    await user.click(screen.getByRole('button', { name: '保存服务' }))

    expect(screen.getByRole('button', { name: '保存中' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '测试已保存配置' })).toBeDisabled()

    gate.resolve()

    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('sends a single save request for a rapid double click', async () => {
    const gate = deferred()
    let patchCount = 0
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, async () => {
        patchCount += 1
        await gate.promise
        return HttpResponse.json(provider({ version: 3 }))
      }),
    )
    renderDialog(provider())
    const save = screen.getByRole('button', { name: '保存服务' })

    fireEvent.click(save)
    fireEvent.click(save)
    await delay(0)

    expect(patchCount).toBe(1)
    gate.resolve()
  })
})

it('locks saved writes and tests until a read-only refresh recovers', async () => {
  const patched = vi.fn(() => HttpResponse.json(provider({ version: 8 })))
  const tested = vi.fn(() => HttpResponse.json({ ...successTest, version: 9 }))
  server.use(
    http.patch(BASE + '/settings/model-providers/provider-1', patched),
    http.post(BASE + '/settings/model-providers/provider-1/test', tested),
  )
  const user = userEvent.setup()
  const onSaved = vi.fn().mockRejectedValueOnce(new Error('refresh failed')).mockResolvedValue(undefined)
  const onClose = vi.fn()
  render(<ProviderSetupDialog provider={provider()} onClose={onClose} onSaved={onSaved} />)
  await user.click(screen.getByRole('button', { name: '保存服务' }))
  const reload = await screen.findByRole('button', { name: '重新读取' })
  expect(screen.getByRole('button', { name: '测试已保存配置' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '保存服务' })).toBeDisabled()
  await user.click(reload)
  await waitFor(() => expect(onClose).toHaveBeenCalledOnce())
  expect(onSaved).toHaveBeenCalledTimes(2)
  expect(patched).toHaveBeenCalledOnce()
  expect(tested).not.toHaveBeenCalled()
})

describe('provider configuration decoupling', () => {
  it.each(['接口地址', 'API Key', '显示别名', '请求头'])('blocks saved-config tests while %s is dirty', async (field) => {
    const testRequest = vi.fn(() => HttpResponse.json(successTest))
    server.use(http.post(`${BASE}/settings/model-providers/provider-1/test`, testRequest))
    const user = userEvent.setup()
    renderDialog(provider())
    if (field === '请求头') {
      await user.click(screen.getByRole('button', { name: '高级设置' }))
      await user.click(screen.getByRole('button', { name: /添加请求头/ }))
      await user.click(screen.getByRole('button', { name: '关闭' }))
    } else {
      if (field === '显示别名') await user.click(screen.getByRole('button', { name: 'vision-chat' }))
      await user.type(screen.getByLabelText(new RegExp(field)), 'changed')
    }
    const button = screen.getByRole('button', { name: '测试已保存配置' })
    expect(button).toBeDisabled()
    expect(screen.getByText(/存在未保存修改，请先保存/)).toBeVisible()
    await user.click(button)
    expect(testRequest).not.toHaveBeenCalled()
  })

  it('preserves capabilities and URL through protocol round trips and cancellation', async () => {
    const original = provider({
      models: [model('vector-model', { supports_chat: false, supports_images: false, supports_embeddings: true })],
    })
    const user = userEvent.setup()
    const { onClose } = renderDialog(original)
    await user.click(screen.getByRole('button', { name: 'vector-model' }))
    const vector = screen.getByRole('radio', { name: '向量' })
    await user.selectOptions(screen.getByLabelText(/接口格式/), 'responses')
    expect(screen.getByRole('button', { name: '保存服务' })).toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent('当前接口格式不支持向量请求')
    expect(vector).toBeChecked()
    expect(vector).toBeDisabled()
    await user.selectOptions(screen.getByLabelText(/接口格式/), 'chat_completions')
    expect(vector).toBeChecked()
    expect(vector).toBeEnabled()
    expect(screen.getByLabelText(/接口地址/)).toHaveValue(original.api_url)
    expect(screen.getByRole('button', { name: '测试已保存配置' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: '取消' }))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('lets users explicitly clear unsupported vector capability without changing model ID', async () => {
    const user = userEvent.setup()
    renderDialog(provider({ models: [model('vision-chat', { supports_embeddings: true })] }))
    await user.click(screen.getByRole('button', { name: 'vision-chat' }))
    await user.selectOptions(screen.getByLabelText(/接口格式/), 'anthropic_messages')
    const vector = screen.getByRole('radio', { name: '向量' })
    expect(vector).toBeDisabled()
    const vision = screen.getByRole('radio', { name: '多模态视觉' })
    await user.click(vision)
    expect(vision).toBeChecked()
    expect(vector).not.toBeChecked()
    expect(screen.getByLabelText('模型 ID')).toBeDisabled()
    expect(screen.getByLabelText('模型 ID')).toHaveValue('vision-chat')
    expect(screen.getByRole('button', { name: '保存服务' })).toBeEnabled()
  })
})

it('saves an unchanged capability payload after a protocol round trip', async () => {
  const original = provider({ models: [model('vision-chat', { supports_embeddings: true }), model('text-chat', { supports_images: false })] })
  const patch = vi.fn()
  server.use(http.patch(`${BASE}/settings/model-providers/provider-1`, async ({ request }) => { patch(await request.json()); return HttpResponse.json(original) }))
  const user = userEvent.setup()
  renderDialog(original)
  await user.selectOptions(screen.getByLabelText(/接口格式/), 'responses')
  await user.selectOptions(screen.getByLabelText(/接口格式/), 'chat_completions')
  await user.click(screen.getByRole('button', { name: '保存服务' }))
  await waitFor(() => expect(patch).toHaveBeenCalledWith({ version: 2, name: original.name, api_url: original.api_url, api_style: original.api_style, headers: {}, models: original.models }))
})
