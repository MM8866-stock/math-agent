// 模块职责：前端自动化测试（frontend/tests/integration/binding-test-refresh.test.tsx）。
//
// 绑定测试失败时后端已经写入失败状态与新的 config_version；界面必须刷新真实状态，
// 否则列表会一直停在「草稿」，管理员会以为配置还没被测试过。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { useCallback, useState, type ReactElement } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { ChatBindingPanel, type ChatBindingCopy } from '@/features/settings/ChatBindingPanel'
import { EmbeddingTab } from '@/features/settings/EmbeddingTab'
import type {
  ModelBindingDto,
  ModelBindingPurposeDto,
  ModelProviderDto,
  ModelProviderModelDto,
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
    supports_embeddings: true,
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
  version: 2,
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
  models: [model('chat-model')],
}

const draftBinding: ModelBindingDto = {
  id: 'binding-draft',
  purpose: 'question_split',
  provider_id: 'provider-1',
  model_name: 'chat-model',
  parameters: {
    temperature: 0.2,
    top_p: 1,
    max_output_tokens: 4096,
    timeout_seconds: 60,
    max_attempts: 2,
    max_input_chars: 20000,
    response_format: 'json_object',
    prompt_version: 'split-v1',
    api_path: '/chat/completions',
  },
  config_version: 1,
  status: 'draft',
  namespace_state: 'trusted',
  enabled: false,
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
}

const failedBinding: ModelBindingDto = {
  ...draftBinding,
  config_version: 2,
  status: 'failed',
}

const draftPurpose: ModelBindingPurposeDto = {
  purpose: 'question_split',
  active: null,
  ready: null,
  draft: draftBinding,
  versions: [draftBinding],
  latest_rebuild: null,
}

const failedPurpose: ModelBindingPurposeDto = {
  ...draftPurpose,
  draft: null,
  versions: [failedBinding],
}

function bindingTestFailure() {
  return HttpResponse.json(
    {
      error: {
        code: 'BINDING_FAILED',
        message: 'Model binding test failed',
        details: { status: 'failed', config_version: 2, failure_reason: 'http_401' },
      },
    },
    { status: 422 },
  )
}

/** 父级列表在刷新后回传后端写入的真实状态，界面必须跟着走。 */
function ChatBindingHarness() {
  const [purposeDto, setPurposeDto] = useState(draftPurpose)
  const onRefresh = useCallback(async () => {
    setPurposeDto(failedPurpose)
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

function EmbeddingHarness() {
  const [purposeDto, setPurposeDto] = useState<ModelBindingPurposeDto>(draftPurpose)
  const onRefresh = useCallback(async () => {
    setPurposeDto(failedPurpose)
  }, [])
  return <EmbeddingTab purpose={purposeDto} providers={[providerDto]} onRefresh={onRefresh} />
}

/** 切题与向量两条绑定路径共用同一套刷新语义，参数化后各自独立执行、互不共享渲染。 */
const refreshCases: Array<[string, () => ReactElement]> = [
  ['切题模型绑定', () => <ChatBindingHarness />],
  ['向量模型绑定', () => <EmbeddingHarness />],
]

describe('binding test failures refresh the stored state', () => {
  it.each(refreshCases)(
    '%s 的绑定测试失败后，草稿被后端写入的失败状态替换',
    async (_label, renderPanel) => {
      server.use(
        http.post(`${BASE}/settings/model-bindings/binding-draft/test`, () => bindingTestFailure()),
      )
      const user = userEvent.setup()
      render(renderPanel())

      expect(screen.getByText('草稿')).toBeVisible()
      await user.click(screen.getByRole('button', { name: '测试' }))

      expect(await screen.findByText('API Key 被拒绝（HTTP 401），请编辑服务并替换密钥。')).toBeVisible()
      await waitFor(() => expect(screen.getByText('失败')).toBeVisible())
      expect(screen.queryByText('草稿')).not.toBeInTheDocument()
    },
  )

  it('keeps the failure message and warns when the refresh fails', async () => {
    server.use(
      http.post(`${BASE}/settings/model-bindings/binding-draft/test`, () => bindingTestFailure()),
    )
    const user = userEvent.setup()
    const onRefresh = vi.fn().mockRejectedValue(new Error('refresh failed'))
    render(
      <ChatBindingPanel
        purpose="question_split"
        purposeDto={draftPurpose}
        providers={[providerDto]}
        copy={COPY}
        onRefresh={onRefresh}
      />,
    )

    await user.click(screen.getByRole('button', { name: '测试' }))

    expect(await screen.findByText('API Key 被拒绝（HTTP 401），请编辑服务并替换密钥。')).toBeVisible()
    expect(await screen.findByText('配置列表刷新失败，请刷新页面确认最新状态。')).toBeVisible()
    expect(onRefresh).toHaveBeenCalledTimes(1)
  })
})
