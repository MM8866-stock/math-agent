// 模块职责：前端自动化测试（frontend/tests/integration/crop-model-settings.test.tsx）。

import { screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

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

/** 用途分组是表格里的 tbody 行组；切题模型是独立标签页的 section。 */
function panel(name: string) {
  return screen.getByRole('rowgroup', { name })
}

/** 切题模型标签页仍是带 aria-label 的 section，不是表格行组。 */
function tabPanel(name: string) {
  return screen.getByRole('region', { name })
}

describe('crop model settings', () => {
  it('dedicates one panel per crop purpose', async () => {
    await openCropTab()

    expect(panel('题目定位模型配置')).toBeVisible()
    expect(panel('主识别（视觉）模型配置')).toBeVisible()
    expect(panel('逐题文本识别模型配置')).toBeVisible()
    expect(panel('审核模型配置')).toBeVisible()
    expect(panel('元数据分析模型配置')).toBeVisible()
    expect(panel('元数据复核模型配置')).toBeVisible()
  })

  it('explains that unconfigured purposes fall back to the split model', async () => {
    await openCropTab()

    const layout = panel('题目定位模型配置')
    expect(within(layout).getByText(/沿用切题模型：text-chat/)).toBeVisible()
    // 切题模型不能接收图片，定位与视觉识别必须说清后果。
    expect(within(layout).getByText(/来源模型未声明图片能力/)).toBeVisible()
  })

  it('does not warn about images on the text-only purpose', async () => {
    await openCropTab()

    const text = panel('逐题文本识别模型配置')
    expect(within(text).getByText(/沿用切题模型：text-chat/)).toBeVisible()
    expect(within(text).queryByText(/未声明图片能力/)).not.toBeInTheDocument()
  })

  it('marks models without image capability when picking a crop model', async () => {
    const user = await openCropTab()

    const layout = panel('题目定位模型配置')
    await user.click(within(layout).getByRole('button', { name: '添加题目定位配置' }))

    const drawer = await screen.findByRole('dialog')
    const select = within(drawer).getByLabelText('模型')
    expect(within(select).getByRole('option', { name: 'text-chat（未声明图片能力）' })).toBeInTheDocument()
    expect(within(select).getByRole('option', { name: 'vision-chat' })).toBeInTheDocument()

    // 选中不能接收图片的模型时给出提醒，但不阻断添加。
    await user.selectOptions(select, 'text-chat')
    expect(within(drawer).getByText(/题目定位需要能接收图片的模型/)).toBeVisible()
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
    await user.click(within(layout).getByRole('button', { name: '添加题目定位配置' }))
    const drawer = await screen.findByRole('dialog')
    await user.selectOptions(within(drawer).getByLabelText('模型'), 'vision-chat')
    await user.click(within(drawer).getByRole('button', { name: '添加配置' }))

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
    const split = tabPanel('切题模型配置')
    await user.click(within(split).getByRole('button', { name: '添加配置' }))
    const drawer = await screen.findByRole('dialog', { name: '添加切题模型配置' })
    await user.selectOptions(within(drawer).getByLabelText('切题模型'), 'vision-chat')
    await user.click(within(drawer).getByRole('button', { name: '添加配置' }))

    await waitFor(() => expect(draftUrl).toBe('/settings/model-bindings/question-split/drafts'))
  })

  it.each([
    ['metadata_analyze', '元数据分析', '元数据分析模型'],
    ['metadata_review', '元数据复核', '元数据复核模型'],
  ])('creates and tests the independent %s binding', async (purpose, title, label) => {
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
    const group = panel(`${label}配置`)
    // 元数据用途是独立绑定：没有专用配置时明确不沿用切题模型。
    expect(within(group).queryByText(/沿用切题模型：/)).toBeNull()
    expect(within(group).getByText(/尚无已启用的专用配置，此用途不可用；不沿用切题模型。/)).toBeVisible()
    await user.click(within(group).getByRole('button', { name: `添加${title}配置` }))
    const drawer = await screen.findByRole('dialog')
    await user.selectOptions(within(drawer).getByLabelText('模型'), 'text-chat')
    expect(within(drawer).getByText(/含关键附图的题目需要图片能力/)).toBeVisible()
    await user.click(within(drawer).getByRole('button', { name: '添加配置' }))
    // 测试会真实调用服务商，先经过计费确认框。
    await user.click(await within(group).findByRole('button', { name: '测试' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: /确认测试/ }))
    await waitFor(() => expect(tested).toBe(true))
    await user.click(await within(group).findByRole('button', { name: '启用' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText(/不改变切题配置/)).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: /启用/ }))
    await waitFor(() => expect(activated).toBe(true))
    // 启用后表格按「已停用 + 当前用途」筛选，先恢复全部用途与已启用视图再看其它用途的来源提示。
    await user.selectOptions(screen.getByLabelText('用途'), 'all')
    await user.click(screen.getByRole('button', { name: /已启用/ }))
    expect(within(panel('题目定位模型配置')).getByText(/沿用切题模型：text-chat/)).toBeVisible()
  })
})

// 旧独立视觉识别/冲突比较/一次视觉复核已合并为「审核模型」：这三个用途只在后端保留历史读取，
// 设置页不再提供它们的配置面板，也不提供恢复继承入口。
it('offers only the six current purposes and no legacy recognition panel', async () => {
  await openCropTab()

  for (const name of ['独立视觉识别模型配置', '冲突比较模型配置', '一次视觉复核模型配置']) {
    expect(screen.queryByRole('rowgroup', { name })).not.toBeInTheDocument()
  }
  for (const name of [
    '题目定位模型配置', '主识别（视觉）模型配置', '逐题文本识别模型配置',
    '审核模型配置', '元数据分析模型配置', '元数据复核模型配置',
  ]) {
    expect(panel(name)).toBeVisible()
  }
  // 审核模型是独立配置：用途说明与来源提示都明确不回退到主视觉或切题模型。
  expect(within(panel('审核模型配置')).getAllByText(/不回退到主视觉或切题模型/).length).toBeGreaterThan(0)
})

it.each(['question_recognize_independent', 'question_recognition_compare', 'question_recognition_recheck'])(
  '历史用途 %s 只由后端保留，设置页不渲染也不提供恢复继承',
  async (purpose) => {
    const inherit = vi.fn()
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () => HttpResponse.json([
        purposeDto('question_extract_vision', [binding('vision', 'question_extract_vision', 'vision-chat')]),
        purposeDto(purpose, [binding('legacy-binding', purpose, 'vision-chat', 7)]),
      ])),
      http.post(`${BASE}/settings/model-bindings/${purpose}/inherit`, inherit),
    )
    const user = await openCropTab()

    expect(screen.queryByRole('button', { name: '恢复继承' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '确认恢复继承' })).not.toBeInTheDocument()
    // 也不出现在用途筛选与流程设置的下拉里。
    const purposeSelect = screen.getByLabelText('用途')
    for (const option of Array.from(purposeSelect.querySelectorAll('option'))) {
      expect(['all', 'question_layout', 'question_extract_vision', 'question_extract_text', 'question_review', 'metadata_analyze', 'metadata_review'])
        .toContain(option.getAttribute('value'))
    }
    expect(inherit).not.toHaveBeenCalled()
    expect(user).toBeTruthy()
  },
)
