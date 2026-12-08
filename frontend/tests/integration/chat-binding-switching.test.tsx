// 模块职责：前端自动化测试（frontend/tests/integration/chat-binding-switching.test.tsx）。
//
// 已测试（ready）与曾启用（retired）的配置都要能再次成为当前配置：界面按列表里的真实
// 状态渲染「启用」，点击后沿用确认弹窗、按该行自己的配置版本调用 activate 接口，再刷新
// 列表。因此同一批配置可以反复 A → B → A，不生成新配置、也不改变配置版本号。

import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { useCallback, useEffect, useState } from 'react'
import { describe, expect, it } from 'vitest'

import { ChatBindingPanel, type ChatBindingCopy } from '@/features/settings/ChatBindingPanel'
import {
  getModelBindings,
  type ModelBindingDto,
  type ModelBindingPurposeDto,
  type ModelProviderDto,
  type ModelProviderModelDto,
} from '@/lib/api'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'

const COPY: ChatBindingCopy = {
  noun: '切题模型',
  heading: '切题模型配置',
  description: '配置切题使用的大模型。',
  empty: '尚未添加切题模型配置',
  modelField: '切题模型',
  activateImpact: '启用后立即对后续导入任务生效。',
  deactivateImpact: '停用后新建导入会被拒绝。',
  deleteImpact: '删除后无法恢复。',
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
    supports_images: null,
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

const providerDto: ModelProviderDto = {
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
  version: 1,
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
  models: [model('split-model-a'), model('split-model-b')],
}

const PARAMETERS: ModelBindingDto['parameters'] = {
  temperature: 0,
  top_p: 1,
  max_output_tokens: 4096,
  timeout_seconds: 120,
  max_attempts: 1,
  max_input_chars: 24000,
  response_format: 'json_object',
  prompt_version: 'split-v1',
  api_path: '/chat/completions',
}

/** 后端列表接口的状态；测试里只改这几个字段，模拟真实的切换结果。 */
interface StoredBinding {
  id: string
  model_name: string
  config_version: number
  status: 'active' | 'ready' | 'retired' | 'draft' | 'failed'
  enabled: boolean
}

function storedBinding(
  id: string,
  configVersion: number,
  status: StoredBinding['status'],
  enabled = true,
): StoredBinding {
  return { id, model_name: `split-model-${id}`, config_version: configVersion, status, enabled }
}

function bindingDto(stored: StoredBinding): ModelBindingDto {
  return {
    id: stored.id,
    purpose: 'question_split',
    provider_id: 'provider-1',
    model_name: stored.model_name,
    parameters: PARAMETERS,
    config_version: stored.config_version,
    status: stored.status,
    namespace_state: 'trusted',
    enabled: stored.enabled,
    created_at: '2026-07-14T00:00:00Z',
    updated_at: '2026-07-14T00:00:00Z',
  }
}

function purposeResponse(stored: StoredBinding[]): ModelBindingPurposeDto {
  const versions = stored.map(bindingDto)
  const latest = (status: StoredBinding['status']) =>
    versions.find((item) => item.status === status) || null
  return {
    purpose: 'question_split',
    active: latest('active'),
    ready: latest('ready'),
    draft: latest('draft'),
    versions,
    latest_rebuild: null,
  }
}

/** 记录切换请求：URL 与请求体都必须按被点击的那一行发送。 */
function installSwitchingBackend(stored: StoredBinding[]) {
  const activations: { bindingId: string; body: unknown }[] = []
  const otherCalls: string[] = []
  server.use(
    http.get(`${BASE}/settings/model-bindings`, () =>
      HttpResponse.json([purposeResponse(stored)]),
    ),
    http.post(
      `${BASE}/settings/model-bindings/:bindingId/activate`,
      async ({ request, params }) => {
        activations.push({ bindingId: String(params.bindingId), body: await request.json() })
        const target = stored.find((item) => item.id === params.bindingId)
        if (!target) return HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND' } }, { status: 404 })
        stored.forEach((item) => {
          if (item.id !== target.id && item.status === 'active') item.status = 'retired'
        })
        target.status = 'active'
        target.enabled = true
        return HttpResponse.json(
          { binding_id: target.id, activated: true, rebuild: null },
          { status: 202 },
        )
      },
    ),
    http.post(`${BASE}/settings/model-bindings/:bindingId/reactivate`, ({ params }) => {
      otherCalls.push(`reactivate:${params.bindingId}`)
      return HttpResponse.json(bindingDto(stored[0]))
    }),
    http.post(`${BASE}/settings/model-bindings/:bindingId/deactivate`, ({ params }) => {
      otherCalls.push(`deactivate:${params.bindingId}`)
      return HttpResponse.json(bindingDto(stored[0]))
    }),
  )
  return { activations, otherCalls }
}

/** 与设置页一致：刷新时重新拉取列表，界面只认后端返回的当前状态。 */
function ChatBindingHarness() {
  const [purposeDto, setPurposeDto] = useState<ModelBindingPurposeDto | null>(null)
  const onRefresh = useCallback(async () => {
    const purposes = await getModelBindings()
    setPurposeDto(purposes.find((item) => item.purpose === 'question_split') || null)
  }, [])
  useEffect(() => {
    let cancelled = false
    void getModelBindings().then((purposes) => {
      if (!cancelled) setPurposeDto(purposes.find((item) => item.purpose === 'question_split') || null)
    })
    return () => { cancelled = true }
  }, [])
  return (
    <ChatBindingPanel
      purpose="question_split"
      purposeDto={purposeDto}
      providers={[providerDto]}
      copy={COPY}
      onRefresh={onRefresh}
    />
  )
}

function rowOf(modelName: string): HTMLElement {
  const heading = screen.getByText(modelName)
  const row = heading.closest('tr')
  if (!row) throw new Error(`找不到 ${modelName} 所在的配置行`)
  return row
}

function versionLabels(): string[] {
  return screen
    .getAllByText(/配置版本 \d+$/)
    .map((node) => node.textContent?.match(/配置版本 \d+$/)?.[0] || '')
    .sort()
}

describe('chat binding switching', () => {
  it('offers 启用 on a retired configuration and switches the current one', async () => {
    const stored = [
      storedBinding('a', 1, 'retired'),
      storedBinding('b', 2, 'active'),
    ]
    const { activations, otherCalls } = installSwitchingBackend(stored)
    const user = userEvent.setup()
    render(<ChatBindingHarness />)

    const retiredRow = await waitFor(() => rowOf('split-model-a'))
    const currentRow = rowOf('split-model-b')
    // 当前配置只提供停用；已停用的历史配置提供启用。
    expect(within(currentRow).getByText('当前使用')).toBeVisible()
    expect(within(currentRow).getByRole('button', { name: '停用' })).toBeVisible()
    expect(within(currentRow).queryByRole('button', { name: '启用' })).not.toBeInTheDocument()
    expect(within(retiredRow).getByText('已停用')).toBeVisible()
    expect(within(retiredRow).queryByRole('button', { name: '停用' })).not.toBeInTheDocument()

    await user.click(within(retiredRow).getByRole('button', { name: '启用' }))

    // 沿用现有确认弹窗，不新增“回滚/历史恢复”之类的操作。
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('启用此切题模型？')).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: '确认启用' }))

    await waitFor(() => expect(activations).toEqual([
      { bindingId: 'a', body: { version: 1 } },
    ]))
    expect(otherCalls).toEqual([])

    // 刷新后界面按后端返回的真实状态渲染：原配置转为已停用，可再次启用。
    await waitFor(() => expect(within(rowOf('split-model-a')).getByText('当前使用')).toBeVisible())
    expect(within(rowOf('split-model-b')).getByText('已停用')).toBeVisible()
    // 切换不新增配置行、不改变配置版本号。
    expect(within(screen.getAllByRole('rowgroup')[1]).getAllByRole('row')).toHaveLength(2)
    expect(versionLabels()).toEqual(['配置版本 1', '配置版本 2'])
  })

  it('switches back to the first configuration without creating new versions', async () => {
    const stored = [
      storedBinding('a', 1, 'retired'),
      storedBinding('b', 2, 'active'),
    ]
    const { activations } = installSwitchingBackend(stored)
    const user = userEvent.setup()
    render(<ChatBindingHarness />)

    const activate = async (modelName: string) => {
      await user.click(within(await waitFor(() => rowOf(modelName))).getByRole('button', { name: '启用' }))
      const dialog = await screen.findByRole('dialog')
      await user.click(within(dialog).getByRole('button', { name: '确认启用' }))
    }

    // A → B
    await activate('split-model-a')
    await waitFor(() => expect(activations).toHaveLength(1))
    await waitFor(() => expect(within(rowOf('split-model-a')).getByText('当前使用')).toBeVisible())

    // B → A：切回来用的是被点击那一行自己的版本，而不是当前最新版本。
    await activate('split-model-b')
    await waitFor(() => expect(activations).toHaveLength(2))
    expect(activations).toEqual([
      { bindingId: 'a', body: { version: 1 } },
      { bindingId: 'b', body: { version: 2 } },
    ])
    await waitFor(() => expect(within(rowOf('split-model-b')).getByText('当前使用')).toBeVisible())
    expect(within(rowOf('split-model-a')).getByText('已停用')).toBeVisible()
    expect(within(screen.getAllByRole('rowgroup')[1]).getAllByRole('row')).toHaveLength(2)
    expect(versionLabels()).toEqual(['配置版本 1', '配置版本 2'])
  })

  it('keeps 启用 on the reactivate endpoint for the paused current configuration', async () => {
    const stored = [storedBinding('a', 1, 'active', false)]
    const { activations, otherCalls } = installSwitchingBackend(stored)
    const user = userEvent.setup()
    render(<ChatBindingHarness />)

    const row = await waitFor(() => rowOf('split-model-a'))
    expect(within(row).getByText('已停用')).toBeVisible()
    await user.click(within(row).getByRole('button', { name: '启用' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认启用' }))

    // 当前但被停用的配置走 reactivate，不能被当成历史配置的切换。
    await waitFor(() => expect(otherCalls).toEqual(['reactivate:a']))
    expect(activations).toEqual([])
  })

  it('never offers 启用 on draft or failed configurations', async () => {
    const stored = [
      storedBinding('a', 1, 'draft', false),
      storedBinding('b', 2, 'failed', false),
      storedBinding('c', 3, 'active'),
    ]
    installSwitchingBackend(stored)
    render(<ChatBindingHarness />)

    const draftRow = await waitFor(() => rowOf('split-model-a'))
    const failedRow = rowOf('split-model-b')
    expect(within(draftRow).getByRole('button', { name: '测试' })).toBeVisible()
    expect(within(failedRow).getByRole('button', { name: '重新测试' })).toBeVisible()
    expect(within(draftRow).queryByRole('button', { name: '启用' })).not.toBeInTheDocument()
    expect(within(failedRow).queryByRole('button', { name: '启用' })).not.toBeInTheDocument()
  })

  it('offers 启用 on a ready configuration that is not current', async () => {
    const stored = [
      storedBinding('a', 1, 'ready'),
      storedBinding('b', 2, 'active'),
    ]
    const { activations } = installSwitchingBackend(stored)
    const user = userEvent.setup()
    render(<ChatBindingHarness />)

    const readyRow = await waitFor(() => rowOf('split-model-a'))
    expect(within(readyRow).getByText('已测试')).toBeVisible()
    await user.click(within(readyRow).getByRole('button', { name: '启用' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '确认启用' }))

    await waitFor(() => expect(activations).toEqual([
      { bindingId: 'a', body: { version: 1 } },
    ]))
  })
})
