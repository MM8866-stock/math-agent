// 模块职责：前端自动化测试（frontend/tests/integration/crop-model-settings.test.tsx）。

import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'

function model(id: string, overrides: Record<string, unknown> = {}) {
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

const provider = {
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
  models: [
    model('vision-chat', { supports_images: true }),
    model('text-chat', { supports_images: false }),
  ],
}

const splitParameters = {
  temperature: 0,
  top_p: 1,
  max_output_tokens: 4096,
  timeout_seconds: 120,
  max_attempts: 1,
  max_input_chars: 24000,
  response_format: 'json_object' as const,
  prompt_version: 'split-v1' as const,
  api_path: '/chat/completions',
}

function binding(id: string, purpose: string, modelName: string, configVersion = 1) {
  return {
    id,
    purpose,
    provider_id: 'provider-1',
    model_name: modelName,
    parameters: { ...splitParameters, prompt_version: purpose.startsWith('metadata_') ? 'metadata-v1' as const : 'split-v1' as const },
    config_version: configVersion,
    status: 'active',
    namespace_state: 'trusted' as const,
    enabled: true,
    created_at: '2026-07-14T00:00:00Z',
    updated_at: '2026-07-14T00:00:00Z',
  }
}

function purposeDto(purpose: string, versions: ReturnType<typeof binding>[] = []) {
  return {
    purpose,
    active: versions.find((item) => item.status === 'active') || null,
    ready: null,
    draft: null,
    versions,
    latest_rebuild: null,
  }
}

/** 切题模型只支持文本，裁剪用途的前两个因此拿不到图片能力。 */
function bindings(versions: ReturnType<typeof binding>[] = []) {
  return ['question_embedding', 'question_split', 'question_layout', 'question_extract_vision', 'question_extract_text', 'metadata_analyze', 'metadata_review']
    .map((purpose) => purposeDto(purpose, versions.filter((item) => item.purpose === purpose)))
}

beforeEach(() => {
  server.use(
    http.get(`${BASE}/settings/model-providers`, () => HttpResponse.json([provider])),
    http.get(`${BASE}/settings/model-bindings`, () =>
      HttpResponse.json(bindings([binding('binding-split', 'question_split', 'text-chat')])),
    ),
  )
})

async function openCropTab() {
  const user = userEvent.setup()
  render(<ModelServiceSettings />)
  await user.click(await screen.findByRole('button', { name: '裁剪模型' }))
  return user
}

function panel(name: string) {
  return screen.getByRole('region', { name })
}

describe('crop model settings', () => {
  it('dedicates one panel per crop purpose', async () => {
    await openCropTab()

    expect(panel('题目定位模型配置')).toBeVisible()
    expect(panel('视觉识别模型配置')).toBeVisible()
    expect(panel('逐题文本识别模型配置')).toBeVisible()
  })

  it('explains that unconfigured purposes fall back to the split model', async () => {
    await openCropTab()

    const layout = panel('题目定位模型配置')
    expect(within(layout).getByText(/沿用切题模型/)).toBeVisible()
    expect(within(layout).getByText('text-chat')).toBeVisible()
    // 切题模型不能接收图片，定位与视觉识别必须说清后果。
    expect(within(layout).getByText(/该模型未声明图片能力/)).toBeVisible()
  })

  it('does not warn about images on the text-only purpose', async () => {
    await openCropTab()

    const text = panel('逐题文本识别模型配置')
    expect(within(text).getByText(/沿用切题模型/)).toBeVisible()
    expect(within(text).queryByText(/未声明图片能力/)).not.toBeInTheDocument()
  })

  it('marks models without image capability when picking a crop model', async () => {
    const user = await openCropTab()

    const layout = panel('题目定位模型配置')
    await user.click(within(layout).getByRole('button', { name: '添加配置' }))

    const select = within(layout).getByLabelText('题目定位模型')
    expect(within(select).getByRole('option', { name: 'text-chat（未声明图片能力）' })).toBeInTheDocument()
    expect(within(select).getByRole('option', { name: 'vision-chat' })).toBeInTheDocument()

    // 选中不能接收图片的模型时给出提醒，但不阻断添加。
    await user.selectOptions(select, 'text-chat')
    expect(within(layout).getByText(/导入会在定位阶段失败/)).toBeVisible()
  })

  it('creates a crop draft through the purpose route', async () => {
    let draftUrl = ''
    let draftPayload: unknown = null
    server.use(
      http.post(`${BASE}/settings/model-bindings/:purpose/drafts`, async ({ request, params }) => {
        draftUrl = `/settings/model-bindings/${params.purpose}/drafts`
        draftPayload = await request.json()
        return HttpResponse.json({ ...binding('binding-new', 'question_layout', 'vision-chat'), status: 'draft' })
      }),
    )
    const user = await openCropTab()

    const layout = panel('题目定位模型配置')
    await user.click(within(layout).getByRole('button', { name: '添加配置' }))
    await user.selectOptions(within(layout).getByLabelText('题目定位模型'), 'vision-chat')
    await user.click(within(layout).getByRole('button', { name: '添加' }))

    await waitFor(() => expect(draftPayload).toEqual({
      provider_id: 'provider-1',
      model_name: 'vision-chat',
    }))
    expect(draftUrl).toBe('/settings/model-bindings/question_layout/drafts')
  })

  it('shows the image capability of every configured binding', async () => {
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json(bindings([
          binding('binding-split', 'question_split', 'text-chat'),
          binding('binding-vision', 'question_extract_vision', 'text-chat'),
        ])),
      ),
    )
    await openCropTab()

    expect(screen.getAllByText('未声明图片能力').length).toBeGreaterThan(0)
    expect(screen.queryByText('可识别图片')).not.toBeInTheDocument()
  })

  it('keeps the split model tab on its own route', async () => {
    let draftUrl = ''
    server.use(
      http.post(`${BASE}/settings/model-bindings/question-split/drafts`, async () => {
        draftUrl = '/settings/model-bindings/question-split/drafts'
        return HttpResponse.json({ ...binding('binding-new', 'question_split', 'vision-chat'), status: 'draft' })
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '切题模型' }))
    const split = panel('切题模型配置')
    await user.click(within(split).getByRole('button', { name: '添加配置' }))
    await user.selectOptions(within(split).getByLabelText('切题模型'), 'vision-chat')
    await user.click(within(split).getByRole('button', { name: '添加' }))

    await waitFor(() => expect(draftUrl).toBe('/settings/model-bindings/question-split/drafts'))
  })

  it.each([
    ['metadata_analyze', '元数据分析模型'],
    ['metadata_review', '元数据复核模型'],
  ])('creates and tests the independent %s binding', async (purpose, label) => {
    let saved = false
    let tested = false
    let activated = false
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () => HttpResponse.json(bindings([
        binding('binding-split', 'question_split', 'text-chat'),
        ...(saved ? [{ ...binding('metadata-binding', purpose, 'text-chat'), status: activated ? 'active' : tested ? 'ready' : 'draft', parameters: { ...splitParameters, prompt_version: 'metadata-v1' as const } }] : []),
      ]))),
      http.post(`${BASE}/settings/model-bindings/${purpose}/drafts`, async ({ request }) => {
        expect(await request.json()).toEqual({ provider_id: 'provider-1', model_name: 'text-chat' })
        saved = true
        return HttpResponse.json({ ...binding('metadata-binding', purpose, 'text-chat'), status: 'draft' })
      }),
      http.post(`${BASE}/settings/model-bindings/metadata-binding/test`, () => {
        tested = true
        return HttpResponse.json({ ...binding('metadata-binding', purpose, 'text-chat'), status: 'ready' })
      }),
      http.post(`${BASE}/settings/model-bindings/metadata-binding/activate`, () => {
        activated = true
        return HttpResponse.json({ binding_id: 'metadata-binding', activated: true, rebuild: null })
      }),
    )
    const user = await openCropTab()
    const group = panel('题目元数据分析')
    expect(within(group).queryByText(/当前未配置专用绑定，运行时沿用切题模型/)).toBeNull()
    expect(within(group).getByText(/metadata-v1/)).toBeVisible()
    const target = panel(`${label}配置`)
    await user.click(within(target).getByRole('button', { name: '添加配置' }))
    await user.selectOptions(within(target).getByLabelText(label), 'text-chat')
    expect(within(target).getByText(/含关键附图的题目需要图片能力/)).toBeVisible()
    await user.click(within(target).getByRole('button', { name: '添加' }))
    await user.click(await within(target).findByRole('button', { name: '测试' }))
    await waitFor(() => expect(tested).toBe(true))
    await user.click(await within(target).findByRole('button', { name: '启用' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText(/不改变切题配置/)).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: /启用/ }))
    await waitFor(() => expect(activated).toBe(true))
    expect(within(panel('题目定位模型配置')).getByText(/沿用切题模型/)).toBeVisible()
  })
})

it('shows three inherited purposes and permits text comparison only', async () => {
  const user = await openCropTab()
  for (const name of ['独立视觉识别模型配置', '冲突比较模型配置', '一次视觉复核模型配置']) {
    expect(within(panel(name)).getByText(/继承当前视觉配置：/)).toBeVisible()
  }
  const vision = panel('独立视觉识别模型配置')
  await user.click(within(vision).getByRole('button', { name: '添加配置' }))
  await user.selectOptions(within(vision).getByLabelText('独立视觉识别模型'), 'text-chat')
  await user.click(within(vision).getByRole('button', { name: '添加' }))
  expect(within(vision).getByRole('alert')).toHaveTextContent('必须使用声明图片能力')
  let payload: unknown
  server.use(http.post(`${BASE}/settings/model-bindings/question_recognition_compare/drafts`, async ({ request }) => {
    payload = await request.json()
    return HttpResponse.json(binding('compare', 'question_recognition_compare', 'text-chat'))
  }))
  const compare = panel('冲突比较模型配置')
  await user.click(within(compare).getByRole('button', { name: '添加配置' }))
  await user.selectOptions(within(compare).getByLabelText('冲突比较模型'), 'text-chat')
  await user.click(within(compare).getByRole('button', { name: '添加' }))
  await waitFor(() => expect(payload).toEqual({ provider_id: 'provider-1', model_name: 'text-chat' }))
})

it.each([false, true])('restores inheritance with a version and handles conflict=%s', async (conflict) => {
  let restored = false
  let payload: unknown
  const purpose = 'question_recognition_recheck'
  const independent = binding('recheck', purpose, 'vision-chat', 7)
  server.use(
    http.get(`${BASE}/settings/model-bindings`, () => HttpResponse.json([
      purposeDto('question_extract_vision', [binding('vision', 'question_extract_vision', 'vision-chat')]),
      purposeDto(purpose, restored ? [] : [independent]),
    ])),
    http.post(`${BASE}/settings/model-bindings/${purpose}/inherit`, async ({ request }) => {
      payload = await request.json()
      if (conflict) return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: 'version conflict' } }, { status: 409 })
      restored = true
      return HttpResponse.json({ purpose, inherited_from: 'question_extract_vision' })
    }),
  )
  const user = await openCropTab()
  const recheck = panel('一次视觉复核模型配置')
  expect(within(recheck).getByText('独立配置')).toBeVisible()
  await user.click(within(recheck).getByRole('button', { name: '恢复继承' }))
  await user.click(screen.getByRole('button', { name: '确认恢复继承' }))
  await waitFor(() => expect(payload).toEqual({ version: 7 }))
  if (conflict) expect(await within(recheck).findByRole('alert')).toHaveTextContent('配置已被其他管理员更新')
  else await waitFor(() => expect(within(recheck).getByText('继承当前视觉配置：vision-chat')).toBeVisible())
})
