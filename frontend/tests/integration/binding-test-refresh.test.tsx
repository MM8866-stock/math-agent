// 绑定测试失败时后端会写入新状态与版本，界面必须重新读取。

import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import type { ModelBindingDto, ModelProviderDto, ModelProviderModelDto } from '@/lib/api'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { modelBindingList, modelBindingPurpose, type ModelRole } from '../helpers/model-binding-fixture'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1/settings'
const BINDINGS = BASE + '/model-bindings'
const chat: ModelProviderModelDto = {
  id: 'chat-model',
  display_name: 'chat-model',
  alias: null,
  context_window: 128_000,
  max_output_tokens: 8_192,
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
}

const provider: ModelProviderDto = {
  id: 'provider-1',
  name: '硅基流动',
  provider_type: 'siliconflow',
  api_url: 'https://api.siliconflow.cn/v1',
  api_style: 'chat_completions',
  enabled: true,
  has_api_key: true,
  key_mask: '****1234',
  connection_status: 'success',
  last_connection_tested_at: '2026-07-14T00:00:00Z',
  header_names: [],
  header_masks: {},
  version: 2,
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
  models: [
    chat,
    { ...chat, id: 'vector-model', display_name: 'vector-model', supports_chat: false, supports_images: false, supports_embeddings: true },
  ],
}

function draftBinding(purpose: ModelRole): ModelBindingDto {
  return {
    id: 'binding-draft',
    purpose,
    provider_id: provider.id,
    model_name: purpose === 'question_embedding' ? 'vector-model' : chat.id,
    parameters: purpose === 'question_embedding'
      ? {
          dimension: 1024, encoding_format: 'float', batch_size: 16, max_concurrency: 2, timeout_seconds: 60,
          max_attempts: 3, max_input_tokens: 8192, batch_token_budget: 24000, vector_text_version: 'question-v1', api_path: '/embeddings',
        }
      : {
          temperature: 0.2, top_p: 1, max_output_tokens: 4096, timeout_seconds: 60, max_attempts: 2,
          max_input_chars: 20000, response_format: 'json_object', prompt_version: 'split-v1', api_path: '/chat/completions',
        },
    config_version: 1, status: 'draft', namespace_state: 'trusted', enabled: false,
    created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
  }
}

function simulateFailure(role: ModelRole, failRefresh = false) {
  let stored = draftBinding(role)
  let unavailable = false
  const tested = vi.fn()
  server.use(
    http.get(BINDINGS, () => unavailable
      ? new HttpResponse(null, { status: 503 })
      : HttpResponse.json(modelBindingList(modelBindingPurpose(role, [stored])))),
    http.post(BINDINGS + '/binding-draft/test', async ({ request }) => {
      tested(await request.json())
      stored = { ...stored, status: 'failed', config_version: 2 }
      unavailable = failRefresh
      return HttpResponse.json({
        error: {
          code: 'BINDING_FAILED', message: 'Model binding test failed',
          details: { status: 'failed', config_version: 2, failure_reason: 'http_401' },
        },
      }, { status: 422 })
    }),
  )
  return { tested, recover: () => { unavailable = false } }
}

beforeEach(() => {
  window.history.replaceState(null, '', '/settings/models?tab=assignments')
  server.use(http.get(BASE + '/model-providers', () => HttpResponse.json([provider])))
})

async function resumeDraft(user: ReturnType<typeof userEvent.setup>, title: string) {
  const slot = within(await screen.findByRole('region', { name: title }))
  await user.click(slot.getByRole('button', { name: '管理配置' }))
  const manage = within(await screen.findByRole('dialog', { name: title + ' · 管理配置' }))
  await user.click(manage.getByRole('button', { name: '继续配置' }))
  return within(await screen.findByRole('dialog', { name: title + ' · 继续配置' }))
}

describe('binding test failures refresh the stored state', () => {
  it.each([
    ['视觉识别模型', 'question_extract_vision'],
    ['一次审核模型', 'question_review'],
    ['向量模型', 'question_embedding'],
  ] as const)('%s displays the persisted failure and permits retry or deletion after reopening', async (title, role) => {
    const { tested } = simulateFailure(role)
    const user = userEvent.setup()
    render(<ModelServiceSettings />)
    const drawer = await resumeDraft(user, title)

    await user.click(drawer.getByRole('button', { name: '测试并启用' }))
    expect(await drawer.findByRole('alert')).toHaveTextContent('API Key 被拒绝（HTTP 401）')
    expect(await drawer.findByRole('button', { name: '重试测试' })).toBeEnabled()
    expect(tested).toHaveBeenCalledExactlyOnceWith({ version: 1 })

    await user.click(drawer.getByRole('button', { name: '关闭' }))
    const reopened = await resumeDraft(user, title)
    expect(reopened.getByRole('button', { name: '重试测试' })).toBeEnabled()
    expect(reopened.getByRole('button', { name: '删除此草稿' })).toBeEnabled()
    expect(reopened.queryByRole('button', { name: '启用配置' })).not.toBeInTheDocument()
  })

  it('blocks writes on a failed refresh and restores actions after an explicit re-read', async () => {
    const { tested, recover } = simulateFailure('question_extract_vision', true)
    const user = userEvent.setup()
    render(<ModelServiceSettings />)
    const drawer = await resumeDraft(user, '视觉识别模型')

    await user.click(drawer.getByRole('button', { name: '测试并启用' }))
    expect(await drawer.findByRole('alert')).toHaveTextContent('API Key 被拒绝（HTTP 401）')
    expect(await drawer.findByText('配置列表刷新失败，请重新读取后再操作。')).toBeVisible()
    const testButton = await drawer.findByRole('button', { name: '测试并启用' })
    expect(testButton).toBeDisabled()
    expect(drawer.getByRole('button', { name: '删除此草稿' })).toBeDisabled()

    await user.click(testButton)
    expect(tested).toHaveBeenCalledExactlyOnceWith({ version: 1 })

    recover()
    const reload = drawer.getByRole('button', { name: '重新读取' })
    await waitFor(() => expect(reload).toBeEnabled())
    await user.click(reload)
    expect(await drawer.findByRole('button', { name: '重试测试' })).toBeEnabled()
    expect(drawer.getByRole('button', { name: '删除此草稿' })).toBeEnabled()
    expect(tested).toHaveBeenCalledOnce()
  })
})
