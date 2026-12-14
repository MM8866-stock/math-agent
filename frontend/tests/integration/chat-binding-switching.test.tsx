// 一次审核模型的当前配置与待启用草稿分别使用自身的乐观锁版本。

import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import type { ModelBindingDto, ModelProviderDto, ModelProviderModelDto } from '@/lib/api'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { modelBindingList, modelBindingPurpose } from '../helpers/model-binding-fixture'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1/settings'
const BINDINGS = BASE + '/model-bindings'
const ROLE = 'question_review'
const TITLE = '一次审核模型'

function model(id: string): ModelProviderModelDto {
  return {
    id, display_name: id, alias: null, context_window: 128_000, max_output_tokens: 8_192,
    thinking_levels: ['off'], default_thinking_level: 'off', supports_reasoning: false,
    supports_chat: true, supports_embeddings: false, supports_images: true, supports_documents: null,
    supports_tools: false, supports_structured_output: false, supports_temperature: true,
    available_for_subagents: false, capabilities: {}, source: 'custom',
  }
}

const provider: ModelProviderDto = {
  id: 'provider-1', name: '硅基流动', provider_type: 'siliconflow',
  api_url: 'https://api.siliconflow.cn/v1', api_style: 'chat_completions',
  enabled: true, has_api_key: true, key_mask: '****1234', connection_status: 'success',
  last_connection_tested_at: '2026-07-14T00:00:00Z', header_names: [], header_masks: {}, version: 1,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
  models: [model('review-current'), model('review-next'), model('review-retired')],
}

const current: ModelBindingDto = {
  id: 'current-review', purpose: ROLE, provider_id: provider.id, model_name: 'review-current',
  parameters: {
    temperature: 0, top_p: 1, max_output_tokens: 4096, timeout_seconds: 120, max_attempts: 1,
    max_input_chars: 24000, response_format: 'json_object', prompt_version: 'split-v1', api_path: '/chat/completions',
  },
  config_version: 3, status: 'active', namespace_state: 'trusted', enabled: true,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
}

const retired = { ...current, id: 'retired-review', model_name: 'review-retired', config_version: 2, status: 'retired', enabled: false }
const ready = { ...current, id: 'next-review', model_name: 'review-next', config_version: 4, status: 'ready', enabled: false }

beforeEach(() => {
  window.history.replaceState(null, '', '/settings/models?tab=assignments')
  server.use(http.get(BASE + '/model-providers', () => HttpResponse.json([provider])))
})

describe('chat role switching', () => {
  it('pauses and resumes the current configuration through the versioned endpoints', async () => {
    let active = current
    const writes: Array<[string, unknown]> = []
    server.use(
      http.get(BINDINGS, () => HttpResponse.json(modelBindingList(modelBindingPurpose(ROLE, [ready, active, retired])))),
      http.post(BINDINGS + '/current-review/deactivate', async ({ request }) => {
        writes.push(['deactivate', await request.json()])
        active = { ...active, enabled: false, config_version: 4 }
        return HttpResponse.json(active)
      }),
      http.post(BINDINGS + '/current-review/reactivate', async ({ request }) => {
        writes.push(['reactivate', await request.json()])
        active = { ...active, enabled: true, config_version: 5 }
        return HttpResponse.json(active)
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)
    const slot = within(await screen.findByRole('region', { name: TITLE }))
    expect(slot.getByText('review-current')).toBeVisible()
    await user.click(slot.getByRole('button', { name: '停用' }))
    const pause = within(await screen.findByRole('dialog', { name: '停用此一次审核模型？' }))
    await user.click(pause.getByRole('button', { name: '确认停用' }))
    expect(await slot.findByText('已停用')).toBeVisible()
    expect(slot.getByText('review-current')).toBeVisible()

    const resume = slot.getByRole('button', { name: '恢复启用' })
    await waitFor(() => expect(resume).toBeEnabled())
    await user.click(resume)
    const confirm = within(await screen.findByRole('dialog', { name: '恢复此一次审核模型？' }))
    await user.click(confirm.getByRole('button', { name: '确认启用' }))
    expect(await slot.findByText('运行中')).toBeVisible()
    expect(writes).toEqual([['deactivate', { version: 3 }], ['reactivate', { version: 4 }]])
    expect(slot.getByText('review-current')).toBeVisible()
  })

  it('keeps the tested draft after a 409 and uses the refreshed version only when the user retries', async () => {
    let versions = [ready, current, retired]
    const attempted: unknown[] = []
    server.use(
      http.get(BINDINGS, () => HttpResponse.json(modelBindingList(modelBindingPurpose(ROLE, versions)))),
      http.post(BINDINGS + '/next-review/activate', async ({ request }) => {
        const body = await request.json() as { version: number }
        attempted.push(body)
        if (body.version === ready.config_version) {
          versions = [{ ...ready, config_version: 5 }, current, retired]
          return HttpResponse.json({ error: { code: 'CONFLICT', message: 'binding version changed' } }, { status: 409 })
        }
        versions = [
          { ...ready, config_version: 5, status: 'active', enabled: true },
          { ...current, status: 'retired', enabled: false },
          retired,
        ]
        return HttpResponse.json({ binding_id: ready.id, activated: true, rebuild: null })
      }),
      http.delete(BINDINGS + `/${ROLE}/retired`, () => {
        const before = versions.length
        versions = versions.filter((item) => item.status !== 'retired')
        return HttpResponse.json({
          purpose: ROLE,
          deleted_count: before - versions.length,
          skipped_count: 0,
          skipped: [],
        })
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)
    const slot = within(await screen.findByRole('region', { name: TITLE }))
    await user.click(slot.getByRole('button', { name: '管理配置' }))
    const manage = within(await screen.findByRole('dialog', { name: TITLE + ' · 管理配置' }))
    const configurations = manage.getByRole('combobox', { name: '选择要处理的配置' })
    await user.selectOptions(configurations, retired.id)
    expect(manage.queryByRole('button', { name: /启用|继续配置/ })).not.toBeInTheDocument()
    await user.selectOptions(configurations, ready.id)
    await user.click(manage.getByRole('button', { name: '继续配置' }))
    const drawer = within(await screen.findByRole('dialog', { name: TITLE + ' · 继续配置' }))

    await user.click(drawer.getByRole('button', { name: '启用配置' }))
    expect(await drawer.findByRole('alert')).toHaveTextContent(/其他管理员更新.*最新版本/)
    expect(drawer.getByLabelText('模型')).toHaveValue('review-next')
    expect(slot.getByText('review-current')).toBeVisible()
    expect(attempted).toEqual([{ version: 4 }])

    const activate = await drawer.findByRole('button', { name: '启用配置' })
    await waitFor(() => expect(activate).toBeEnabled())
    await user.click(activate)
    expect(await drawer.findByText('配置已启用，已自动删除旧版本。')).toBeVisible()
    expect(attempted).toEqual([{ version: 4 }, { version: 5 }])
    const close = drawer.getByRole('button', { name: '关闭' })
    await waitFor(() => expect(close).toBeEnabled())
    await user.click(close)
    expect(await slot.findByText('review-next')).toBeVisible()
  })

  it('deletes all retired versions in one click from the manage drawer', async () => {
    const olderRetired: ModelBindingDto = { ...retired, id: 'retired-old', model_name: 'review-older', config_version: 1 }
    let versions: ModelBindingDto[] = [current, retired, olderRetired]
    server.use(
      http.get(BINDINGS, () => HttpResponse.json(modelBindingList(modelBindingPurpose(ROLE, versions)))),
      http.delete(BINDINGS + `/${ROLE}/retired`, () => {
        const before = versions.length
        versions = versions.filter((item) => item.status !== 'retired')
        return HttpResponse.json({
          purpose: ROLE,
          deleted_count: before - versions.length,
          skipped_count: 0,
          skipped: [],
        })
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)
    const slot = within(await screen.findByRole('region', { name: TITLE }))
    await user.click(slot.getByRole('button', { name: '管理配置' }))
    const manage = within(await screen.findByRole('dialog', { name: TITLE + ' · 管理配置' }))
    const clearButton = manage.getByRole('button', { name: '删除全部旧版（2）' })
    await user.click(clearButton)
    const dialog = within(await screen.findByRole('dialog', { name: '删除全部 2 个旧版本？' }))
    await user.click(dialog.getByRole('button', { name: '确认删除旧版' }))
    expect(await manage.findByText('已删除 2 个旧版本。')).toBeVisible()
    const configurations = within(manage.getByRole('combobox', { name: '选择要处理的配置' }))
    expect(configurations.getAllByRole('option')).toHaveLength(1)
    expect(configurations.getByRole('option', { name: /当前使用/ })).toBeInTheDocument()
  })
})
