// 模块职责：模型服务设置页与业务槽位的集成测试。

import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import type { ModelBindingDto, ModelProviderDto, ModelProviderModelDto } from '@/lib/api'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { modelBindingList, modelBindingPurpose, type ModelRole } from '../helpers/model-binding-fixture'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BINDINGS = BASE + '/settings/model-bindings'

function model(id: string, supportsImages: boolean): ModelProviderModelDto {
  return {
    id, display_name: id, alias: null, context_window: 128_000, max_output_tokens: 8_192,
    thinking_levels: ['off'], default_thinking_level: 'off', supports_reasoning: false,
    supports_chat: true, supports_embeddings: false, supports_images: supportsImages,
    supports_documents: null, supports_tools: false, supports_structured_output: false, supports_temperature: true,
    available_for_subagents: false, capabilities: {}, source: 'remote',
  }
}

const provider: ModelProviderDto = {
  id: 'provider-1', name: '硅基流动', provider_type: 'siliconflow',
  api_url: 'https://api.siliconflow.cn/v1', api_style: 'chat_completions',
  enabled: true, has_api_key: true, key_mask: '****1234', connection_status: 'success',
  last_connection_tested_at: '2026-07-14T00:00:00Z', header_names: [], header_masks: {}, version: 1,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
  models: [model('vision-chat', true), model('other-vision-chat', true), model('text-chat', false)],
}

function binding(purpose: ModelRole, modelName: string, options: Partial<ModelBindingDto> = {}): ModelBindingDto {
  return {
    id: purpose + '-binding', purpose, provider_id: provider.id, model_name: modelName,
    parameters: {
      temperature: 0, top_p: 1, max_output_tokens: 4_096, timeout_seconds: 120, max_attempts: 1,
      max_input_chars: 24_000, response_format: 'json_object', prompt_version: 'split-v1', api_path: '/chat/completions',
    },
    config_version: 1, status: 'active', namespace_state: 'trusted', enabled: true,
    created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
    ...options,
  }
}

beforeEach(() => {
  server.use(
    http.get(BASE + '/settings/model-providers', () => HttpResponse.json([provider])),
    http.get(BINDINGS, () => HttpResponse.json(modelBindingList())),
  )
})

async function openAssignments() {
  const user = userEvent.setup()
  render(<ModelServiceSettings />)
  const navigation = await screen.findByRole('navigation', { name: '模型设置标签' })
  await user.click(within(navigation).getByRole('button', { name: '业务模型分配' }))
  return user
}

function slot(name: string) {
  return within(screen.getByRole('region', { name }))
}

describe('model service navigation', () => {
  it('offers two configuration tabs and a read-only call history', async () => {
    const user = userEvent.setup()
    render(<ModelServiceSettings />)
    const nav = within(await screen.findByRole('navigation', { name: '模型设置标签' }))
    expect(nav.getAllByRole('button')).toHaveLength(3)
    for (const name of ['服务商与模型', '业务模型分配', '调用明细']) {
      expect(nav.getByRole('button', { name })).toBeVisible()
    }
    expect(screen.getByRole('button', { name: '添加 AI 服务' })).toBeVisible()

    await user.click(nav.getByRole('button', { name: '业务模型分配' }))
    expect(screen.getByRole('region', { name: '视觉识别模型' })).toBeVisible()
    expect(new URLSearchParams(location.search).get('tab')).toBe('assignments')
    await user.click(nav.getByRole('button', { name: '服务商与模型' }))
    expect(screen.getByRole('button', { name: '添加 AI 服务' })).toBeVisible()
  })

  it('opens the role selected by a direct link', async () => {
    window.history.replaceState(null, '', '/settings/models?tab=assignments&purpose=question_embedding')
    render(<ModelServiceSettings />)
    await waitFor(() => expect(screen.getByRole('region', { name: '向量模型' })).toHaveFocus())
  })

  it('focuses the exact role linked by the provider blocking explanation', async () => {
    const current = binding('question_review', 'vision-chat')
    server.use(http.get(BINDINGS, () => HttpResponse.json(modelBindingList(modelBindingPurpose('question_review', [current])))))
    const user = userEvent.setup()
    render(<ModelServiceSettings />)
    await user.click(await screen.findByRole('button', { name: '前往一次审核模型' }))
    expect(screen.getByRole('region', { name: '一次审核模型' })).toHaveFocus()
    const query = new URLSearchParams(location.search)
    expect(query.get('tab')).toBe('assignments')
    expect(query.get('purpose')).toBe('question_review')
  })
})

describe('business assignment slots', () => {
  it('shows three required roles and optional secondary review and keeps retired configurations out of the assignment panel', async () => {
    const current = binding('question_extract_vision', 'vision-chat', { config_version: 2 })
    const retired = binding('question_extract_vision', 'other-vision-chat', { id: 'old-vision', status: 'retired', enabled: false })
    server.use(http.get(BINDINGS, () => HttpResponse.json(modelBindingList(modelBindingPurpose('question_extract_vision', [current, retired])))))
    await openAssignments()

    const assignments = slot('业务模型分配')
    expect(assignments.getAllByRole('region')).toHaveLength(6)
    expect(slot('二次审核模型').getByText('未启用（可选）')).toBeVisible()
    expect(slot('二次审核模型').getByRole('button', { name: '配置模型' })).toBeEnabled()
    expect(slot('答案与解析生成模型').getByText('未启用（可选）')).toBeVisible()
    expect(slot('英语固定搭配分级').getByText('未启用（可选）')).toBeVisible()
    expect(slot('答案与解析生成模型').getByRole('button', { name: '配置模型' })).toBeEnabled()
    expect(slot('英语固定搭配分级').getByRole('button', { name: '配置模型' })).toBeEnabled()
    const vision = slot('视觉识别模型')
    expect(vision.getByText('vision-chat')).toBeVisible()
    expect(vision.getByRole('button', { name: '更换模型' })).toBeEnabled()
    for (const name of ['一次审核模型', '向量模型']) {
      const unconfigured = slot(name)
      expect(unconfigured.getByText('未配置')).toBeVisible()
      expect(unconfigured.getByRole('button', { name: '配置模型' })).toBeEnabled()
    }
    expect(assignments.queryByText('other-vision-chat')).not.toBeInTheDocument()
    expect(assignments.queryByRole('button', { name: /历史版本|增强与兼容|流程参数|恢复继承/ })).not.toBeInTheDocument()
  })

  it('blocks a chat-only model for the visual role', async () => {
    const user = await openAssignments()
    await user.click(slot('视觉识别模型').getByRole('button', { name: '配置模型' }))
    const drawer = within(await screen.findByRole('dialog', { name: '视觉识别模型 · 配置模型' }))
    await user.selectOptions(drawer.getByLabelText('模型'), 'text-chat')
    expect(drawer.getByRole('alert')).toHaveTextContent(/图片/)
    expect(drawer.getByRole('button', { name: '测试并启用' })).toBeDisabled()
  })

  it('keeps unsaved model selection on return and restores focus after discarding it', async () => {
    const user = await openAssignments()
    const trigger = slot('视觉识别模型').getByRole('button', { name: '配置模型' })
    await user.click(trigger)
    const dialog = await screen.findByRole('dialog', { name: '视觉识别模型 · 配置模型' })
    expect(dialog.tagName).toBe('DIALOG')
    expect(dialog).toHaveAttribute('open')
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    const drawer = within(dialog)
    await user.selectOptions(drawer.getByLabelText('模型'), 'other-vision-chat')
    await user.click(drawer.getByRole('button', { name: '关闭' }))
    const discard = () => within(screen.getByRole('dialog', { name: '放弃未保存的修改？' }))
    await user.click(discard().getByRole('button', { name: '返回' }))
    expect(drawer.getByLabelText('模型')).toHaveValue('other-vision-chat')
    await user.click(drawer.getByRole('button', { name: '关闭' }))
    await user.click(discard().getByRole('button', { name: '放弃修改并关闭' }))
    await waitFor(() => expect(dialog).not.toBeInTheDocument())
    expect(trigger).toHaveFocus()
  })
})
