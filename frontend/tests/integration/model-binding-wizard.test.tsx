import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import type { EmbeddingRebuildDto, ModelBindingDto, ModelProviderDto, ModelProviderModelDto } from '@/lib/api'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { modelBindingList, modelBindingPurpose, type ModelRole } from '../helpers/model-binding-fixture'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BINDINGS = BASE + '/settings/model-bindings'

const vision: ModelProviderModelDto = {
  id: 'vision-model', display_name: 'Vision model', alias: null,
  context_window: 1_000_000, max_output_tokens: 128_000,
  thinking_levels: ['off'], default_thinking_level: 'off', supports_reasoning: false,
  supports_chat: true, supports_embeddings: false, supports_images: true, supports_documents: null,
  supports_tools: false, supports_structured_output: false, supports_temperature: true,
  available_for_subagents: false, capabilities: {}, source: 'custom',
}
const vector: ModelProviderModelDto = {
  ...vision, id: 'vector-new', display_name: 'New vector model', context_window: 8_192, max_output_tokens: 4_096,
  supports_chat: false, supports_embeddings: true, supports_images: false, supports_temperature: false,
}
const provider: ModelProviderDto = {
  id: 'provider-1', name: '模型网关', provider_type: 'custom',
  api_url: 'https://example.invalid/v1', api_style: 'chat_completions',
  enabled: true, has_api_key: true, key_mask: '****1234', connection_status: 'success',
  last_connection_tested_at: '2026-07-14T00:00:00Z', header_names: [], header_masks: {}, version: 1,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
  models: [vision, vector, { ...vector, id: 'vector-current', display_name: 'Current vector model' }],
}
const draft: ModelBindingDto = {
  id: 'vision-draft', purpose: 'question_extract_vision', provider_id: provider.id, model_name: vision.id,
  parameters: {
    temperature: 0, top_p: 1, max_output_tokens: 128_000, timeout_seconds: 120, max_attempts: 1,
    max_input_chars: 24_000, response_format: 'json_object', prompt_version: 'split-v1', api_path: '/chat/completions',
  },
  config_version: 4, status: 'draft', namespace_state: 'trusted', enabled: false,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
}
const failed = { ...draft, status: 'failed', config_version: 5 }

function modelProbeError() {
  return HttpResponse.json({ error: {
    code: 'BINDING_FAILED', message: 'Model binding test failed',
    details: { status: 'failed', config_version: failed.config_version, failure_reason: 'http_401' },
  } }, { status: 422 })
}

function slot(name: string) {
  return within(screen.getByRole('region', { name }))
}

async function openWizard(title: string, action = '配置模型') {
  const user = userEvent.setup()
  window.history.replaceState(null, '', '/settings/models?tab=assignments')
  render(<ModelServiceSettings />)
  const purposeSlot = within(await screen.findByRole('region', { name: title }))
  await user.click(purposeSlot.getByRole('button', { name: action }))
  const drawer = within(await screen.findByRole('dialog', { name: title + ' · ' + action }))
  return { user, drawer }
}

beforeEach(() => {
  server.use(
    http.get(BASE + '/settings/model-providers', () => HttpResponse.json([provider])),
    http.get(BINDINGS, () => HttpResponse.json(modelBindingList())),
  )
})

describe('model binding wizard', () => {
  it.each([
    ['question_extract_vision', '视觉识别模型'],
    ['question_review', '一次审核模型'],
    ['question_secondary_review', '二次审核模型'],
  ] as const)('%s saves, tests and activates using the returned versions', async (role, title) => {
    const releaseTest = Promise.withResolvers<void>()
    const requests: Array<readonly [string, unknown]> = []
    const created = { ...draft, id: role + '-draft', purpose: role }
    let versions: ModelBindingDto[] = []
    server.use(
      http.get(BINDINGS, () => HttpResponse.json(modelBindingList(modelBindingPurpose(role, versions)))),
      http.post(BINDINGS + '/' + role + '/drafts', async ({ request }) => {
        requests.push(['save', await request.json()])
        versions = [created]
        return HttpResponse.json(created, { status: 201 })
      }),
      http.post(BINDINGS + '/' + created.id + '/test', async ({ request }) => {
        requests.push(['test', await request.json()])
        await releaseTest.promise
        const tested = { ...created, status: 'ready', config_version: 5 }
        versions = [tested]
        return HttpResponse.json(tested)
      }),
      http.post(BINDINGS + '/' + created.id + '/activate', async ({ request }) => {
        requests.push(['activate', await request.json()])
        versions = [{ ...created, status: 'active', enabled: true, config_version: 5 }]
        return HttpResponse.json({ binding_id: created.id, activated: true, rebuild: null }, { status: 202 })
      }),
    )

    const { user, drawer } = await openWizard(title)
    expect(within(drawer.getByLabelText('模型')).queryByRole('option', { name: /New vector model/ })).not.toBeInTheDocument()
    await user.click(drawer.getByRole('button', { name: '测试并启用' }))
    try {
      await waitFor(() => expect(requests).toEqual([
        ['save', { provider_id: provider.id, model_name: vision.id }],
        ['test', { version: 4 }],
      ]))
      expect(drawer.getByText('正在测试模型…')).toBeVisible()
    } finally {
      releaseTest.resolve()
    }

    expect(await drawer.findByText('配置已启用。')).toBeVisible()
    expect(requests[2]).toEqual(['activate', { version: 5 }])
    const close = drawer.getByRole('button', { name: '关闭' })
    await waitFor(() => expect(close).toBeEnabled())
    await user.click(close)
    expect(await slot(title).findByText('运行中')).toBeVisible()
    expect(slot(title).getByText('Vision model')).toBeVisible()
  })

  it('stops at a failed test and retries the same draft with the persisted version', async () => {
    let versions: ModelBindingDto[] = []
    const create = vi.fn(() => HttpResponse.json(draft))
    const testedVersions: unknown[] = []
    const activation = vi.fn(() => {
      versions = [{ ...draft, status: 'active', enabled: true, config_version: 6 }]
      return HttpResponse.json({ binding_id: draft.id, activated: true, rebuild: null })
    })
    server.use(
      http.get(BINDINGS, () => HttpResponse.json(modelBindingList(modelBindingPurpose('question_extract_vision', versions)))),
      http.post(BINDINGS + '/question_extract_vision/drafts', create),
      http.post(BINDINGS + '/vision-draft/test', async ({ request }) => {
        testedVersions.push(await request.json())
        if (testedVersions.length === 1) {
          versions = [failed]
          return modelProbeError()
        }
        const ready = { ...failed, status: 'ready', config_version: 6 }
        versions = [ready]
        return HttpResponse.json(ready)
      }),
      http.post(BINDINGS + '/vision-draft/activate', activation),
    )

    const { user, drawer } = await openWizard('视觉识别模型')
    await user.click(drawer.getByRole('button', { name: '测试并启用' }))
    expect(await drawer.findByRole('alert')).toHaveTextContent('API Key 被拒绝')
    expect(activation).not.toHaveBeenCalled()
    const retry = await drawer.findByRole('button', { name: '重试测试' })
    expect(drawer.getByRole('button', { name: '删除此草稿' })).toBeEnabled()

    await user.click(retry)
    expect(await drawer.findByText('配置已启用。')).toBeVisible()
    expect(create).toHaveBeenCalledOnce()
    expect(testedVersions).toEqual([{ version: 4 }, { version: 5 }])
  })

  it('locks writes when the binding list refresh fails and deletes the failed draft after recovery', async () => {
    const role: ModelRole = 'question_extract_vision'
    let versions: ModelBindingDto[] = []
    let unavailable = false
    const removed = vi.fn()
    server.use(
      http.get(BINDINGS, () => unavailable ? new HttpResponse(null, { status: 503 }) : HttpResponse.json(modelBindingList(modelBindingPurpose(role, versions)))),
      http.post(BINDINGS + '/question_extract_vision/drafts', () => HttpResponse.json(draft)),
      http.post(BINDINGS + '/vision-draft/test', () => {
        versions = [failed]
        unavailable = true
        return modelProbeError()
      }),
      http.delete(BINDINGS + '/vision-draft', ({ request }) => {
        const query = new URL(request.url).searchParams
        removed(query.get('version'), query.get('expected_status'))
        versions = []
        return new HttpResponse(null, { status: 204 })
      }),
    )

    const { user, drawer } = await openWizard('视觉识别模型')
    await user.click(drawer.getByRole('button', { name: '测试并启用' }))
    expect(await drawer.findByText('配置列表刷新失败，请重新读取后再操作。')).toBeVisible()
    const reload = drawer.getByRole('button', { name: '重新读取' })
    for (const name of ['重试测试', '删除此草稿', '启用配置']) {
      expect(drawer.queryAllByRole('button', { name }).every((button) => (button as HTMLButtonElement).disabled)).toBe(true)
    }

    unavailable = false
    await waitFor(() => expect(reload).toBeEnabled())
    await user.click(reload)
    const deleteDraft = await drawer.findByRole('button', { name: '删除此草稿' })
    expect(deleteDraft).toBeEnabled()
    await user.click(deleteDraft)
    const confirmation = within(screen.getByRole('dialog', { name: '删除此草稿？' }))
    await user.click(confirmation.getByRole('button', { name: '确认删除' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(removed).toHaveBeenCalledWith('5', 'failed')
    expect(slot('视觉识别模型').getByRole('button', { name: '配置模型' })).toBeEnabled()
  })

  it('requires a second confirmation before a stored question vector rebuild starts', async () => {
    const oldVector: ModelBindingDto = {
      ...draft, purpose: 'question_embedding', id: 'vector-active', model_name: 'vector-current', status: 'active', enabled: true,
      parameters: {
        dimension: 1024, encoding_format: 'float', batch_size: 16, max_concurrency: 2, timeout_seconds: 60,
        max_attempts: 3, max_input_tokens: 8192, batch_token_budget: 24000, vector_text_version: 'question-v1', api_path: '/embeddings',
      },
    }
    const newVector = { ...oldVector, id: 'vector-draft', model_name: vector.id, status: 'draft', enabled: false }
    const ready = { ...newVector, status: 'ready', config_version: 5 }
    const rebuild: EmbeddingRebuildDto = {
      id: 'rebuild-new', old_binding_id: oldVector.id, new_binding_id: newVector.id, status: 'queued',
      total_count: 20, processed_count: 0, failed_count: 0, progress: 0, current_error: null,
      cancel_requested: false, retry_count: 0, started_at: null, completed_at: null,
    }
    let versions = [oldVector]
    let latestRebuild: EmbeddingRebuildDto | null = null
    const draftRequest = vi.fn()
    const activationRequests: unknown[] = []
    server.use(
      http.get(BINDINGS, () => HttpResponse.json(modelBindingList(modelBindingPurpose('question_embedding', versions, latestRebuild)))),
      http.post(BINDINGS + '/question_embedding/drafts', async ({ request }) => {
        draftRequest(await request.json())
        versions = [newVector, oldVector]
        return HttpResponse.json(newVector)
      }),
      http.post(BINDINGS + '/vector-draft/test', () => {
        versions = [ready, oldVector]
        return HttpResponse.json(ready)
      }),
      http.post(BINDINGS + '/vector-draft/activate', async ({ request }) => {
        const body = await request.json() as { version: number; confirm_rebuild: boolean }
        activationRequests.push(body)
        if (!body.confirm_rebuild) {
          return HttpResponse.json({ binding_id: newVector.id, activated: false, rebuild: null, confirmation_question_count: 20 })
        }
        latestRebuild = rebuild
        versions = [{ ...ready, status: 'rebuilding' }, oldVector]
        return HttpResponse.json({ binding_id: newVector.id, activated: false, rebuild })
      }),
      http.get(BASE + '/settings/embedding-rebuilds/rebuild-new', () => HttpResponse.json(rebuild)),
    )

    const { user, drawer } = await openWizard('向量模型', '更换模型')
    const select = drawer.getByLabelText('模型')
    expect(within(select).queryByRole('option', { name: /Vision model/ })).not.toBeInTheDocument()
    await user.selectOptions(select, vector.id)
    await user.click(drawer.getByRole('button', { name: '测试并启用' }))

    const confirmation = within(await screen.findByRole('dialog', { name: '确认向量重建？' }))
    expect(confirmation.getByText(/20 道题.*全量重建.*继续使用当前配置/)).toBeVisible()
    expect(draftRequest).toHaveBeenCalledWith({ provider_id: provider.id, model_name: vector.id })
    expect(activationRequests).toEqual([{ version: 5, confirm_rebuild: false }])
    expect(screen.queryByRole('progressbar', { name: '向量重建' })).not.toBeInTheDocument()

    await user.click(confirmation.getByRole('button', { name: '确认启用' }))
    expect(await drawer.findByText(/向量重建已启动.*完成后切换配置/)).toBeVisible()
    expect(activationRequests).toEqual([
      { version: 5, confirm_rebuild: false },
      { version: 5, confirm_rebuild: true },
    ])
    const close = drawer.getByRole('button', { name: '关闭' })
    await waitFor(() => expect(close).toBeEnabled())
    await user.click(close)
    const vectorSlot = slot('向量模型')
    expect(vectorSlot.getByText('Current vector model')).toBeVisible()
    expect(await screen.findByRole('progressbar', { name: '向量重建' })).toHaveAttribute('aria-valuenow', '0')
  })
})
