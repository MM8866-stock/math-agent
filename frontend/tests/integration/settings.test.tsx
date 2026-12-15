// 模块职责：前端自动化测试（frontend/tests/integration/settings.test.tsx）。

import { screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render, renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { AssignmentPanel } from '@/features/settings/AssignmentPanel'
import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import { ProviderTab } from '@/features/settings/ProviderTab'
import { ReviewPolicySettings } from '@/features/settings/ReviewPolicySettings'
import type {
  EmbeddingParametersDto,
  ModelBindingDto,
  ModelBindingPurposeDto,
  ModelProviderDto,
  ModelProviderModelDto,
} from '@/lib/api'
import { modelBindingList, modelBindingPurpose } from '../helpers/model-binding-fixture'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const embeddingModel: ModelProviderModelDto = {
  id: 'Qwen/Qwen3-Embedding-8B',
  display_name: 'Qwen3 Embedding',
  alias: null,
  context_window: 8192,
  max_output_tokens: 4096,
  thinking_levels: [],
  default_thinking_level: null,
  supports_reasoning: false,
  supports_chat: false,
  supports_embeddings: true,
  supports_images: null,
  supports_documents: null,
  supports_tools: false,
  supports_structured_output: false,
  supports_temperature: false,
  available_for_subagents: false,
  capabilities: {},
  source: 'custom',
}
const provider: ModelProviderDto = {
  id: 'provider-1',
  name: '硅基流动',
  provider_type: 'siliconflow',
  api_url: 'https://api.siliconflow.cn/v1',
  enabled: true,
  has_api_key: true,
  key_mask: '****1234',
  connection_status: 'success',
  last_connection_tested_at: '2026-07-14T00:00:00Z',
  version: 2,
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
  api_style: 'chat_completions',
  models: [embeddingModel],
  header_names: [],
  header_masks: {},
}
const parameters: EmbeddingParametersDto = {
  dimension: 1024,
  encoding_format: 'float',
  batch_size: 16,
  max_concurrency: 2,
  timeout_seconds: 60,
  max_attempts: 3,
  max_input_tokens: 8192,
  batch_token_budget: 24000,
  vector_text_version: 'question-v1',
  api_path: '/embeddings',
}
const activeBinding = {
  id: 'binding-active',
  purpose: 'question_embedding',
  provider_id: 'provider-1',
  model_name: 'Qwen/Qwen3-Embedding-8B',
  parameters,
  config_version: 1,
  status: 'active',
  namespace_state: 'trusted' as const,
  enabled: true,
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
}
const failedBinding = {
  ...activeBinding,
  id: 'binding-failed',
  config_version: 2,
  status: 'failed',
  enabled: false,
}

beforeEach(() => {
  localStorage.clear()
  window.history.replaceState(null, '', '/')
  server.use(
    http.get(`${BASE}/settings/model-providers`, () => HttpResponse.json([provider])),
    http.get(`${BASE}/settings/model-bindings`, () =>
      HttpResponse.json(modelBindingList(bindingPurpose(null))),
    ),
    http.get(`${BASE}/settings/review-policy`, () =>
      HttpResponse.json({
        version: 1,
        auto_approve_enabled: true,
        auto_approve_min_confidence: 0.99,
        provisional_min_confidence: 0.95,
        random_sample_rate: 0.05,
        duplicate_detection_enabled: true,
        similar_candidate_threshold: 0.92,
        auto_duplicate_threshold: 0.98,
      }),
    ),
  )
})

describe('administrator settings', () => {
  it('opens provider tab by default and recognizes backend success connection status', async () => {
    render(<ModelServiceSettings />)

    expect(await screen.findByRole('button', { name: '添加 AI 服务' })).toBeVisible()
    expect(screen.getByText('连接正常')).toBeVisible()
    expect(screen.getByRole('button', { name: '服务商已连通 1/1' })).toBeVisible()
    expect(screen.queryByDisplayValue('sk-secret-value')).not.toBeInTheDocument()
  })

  it('does not mark paused active bindings as ready in the readiness checklist', async () => {
    const pausedActive: ModelBindingDto = { ...activeBinding, enabled: false }
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json(modelBindingList(bindingPurpose(null, pausedActive))),
      ),
    )

    render(<ModelServiceSettings />)

    const status = within(await screen.findByRole('region', { name: '模型服务状态' }))
    expect(status.getByRole('button', { name: '向量模型 · 已停用' })).toBeVisible()
    expect(status.queryByRole('button', { name: '向量模型 · 就绪' })).not.toBeInTheDocument()
  })

  it('shows readiness for required and optional roles and focuses the missing role', async () => {
    const visionModel: ModelProviderModelDto = {
      ...embeddingModel,
      id: 'qwen-vl-max',
      display_name: 'Qwen VL Max',
      supports_chat: true,
      supports_embeddings: false,
      supports_images: true,
    }
    const visionBinding: ModelBindingDto = {
      ...activeBinding,
      id: 'binding-vision',
      purpose: 'question_extract_vision',
      model_name: 'qwen-vl-max',
      parameters: {
        temperature: 0, top_p: 1, max_output_tokens: 4096, timeout_seconds: 120, max_attempts: 1,
        max_input_chars: 24000, response_format: 'json_object', prompt_version: 'split-v1', api_path: '/chat/completions',
      },
    }
    server.use(
      http.get(`${BASE}/settings/model-providers`, () =>
        HttpResponse.json([{ ...provider, models: [embeddingModel, visionModel] }]),
      ),
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json(modelBindingList(
          bindingPurpose(null),
          modelBindingPurpose('question_extract_vision', [visionBinding]),
        )),
      ),
    )

    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    const status = within(await screen.findByRole('region', { name: '模型服务状态' }))
    expect(status.getAllByRole('button')).toHaveLength(6)
    expect(status.getByRole('button', { name: '二次审核模型 · 未启用（可选）' })).toBeVisible()
    expect(status.getByRole('button', { name: '答案与解析生成模型 · 未启用（可选）' })).toBeVisible()
    expect(status.getByRole('button', { name: '视觉识别模型 · 就绪' })).toBeVisible()
    expect(status.getByRole('button', { name: '向量模型 · 就绪' })).toBeVisible()
    await user.click(status.getByRole('button', { name: '一次审核模型 · 未配置' }))
    expect(screen.getByRole('region', { name: '一次审核模型' })).toHaveFocus()
  })

  it('keeps the current embedding configuration visible while another version failed', async () => {
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '业务模型分配' }))
    const embedding = within(screen.getByRole('region', { name: '向量模型' }))
    expect(embedding.getByText('运行中')).toBeVisible()
    expect(embedding.getByText('Qwen3 Embedding')).toBeVisible()
    await user.click(embedding.getByRole('button', { name: '管理配置' }))
    const versions = within(await screen.findByRole('dialog', { name: '向量模型 · 管理配置' }))
    const chooser = within(versions.getByRole('combobox', { name: '选择要处理的配置' }))
    expect(chooser.getByRole('option', { name: /当前使用/ })).toBeInTheDocument()
    expect(chooser.getByRole('option', { name: /失败/ })).toBeInTheDocument()
    expect(versions.getByRole('button', { name: '继续配置' })).toBeEnabled()
    expect(screen.queryByText('当前检索仍使用原配置')).not.toBeInTheDocument()
  })

  it('does not claim that search remains available while repair is quarantined', async () => {
    const quarantined: ModelBindingDto = { ...activeBinding, namespace_state: 'quarantined' }
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json(modelBindingList(bindingPurpose(rebuild('failed', 0.5), quarantined))),
      ),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '业务模型分配' }))
    const embedding = within(screen.getByRole('region', { name: '向量模型' }))
    expect(embedding.getByText('异常')).toBeVisible()
    expect(embedding.getByText(/检索和新导入暂不可用/)).toBeVisible()
    expect(screen.queryByText('当前检索仍使用原配置')).not.toBeInTheDocument()
  })

  it('restores the latest rebuild from the server for another administrator', async () => {
    let rebuildRead = false
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json(modelBindingList(bindingPurpose(rebuild('failed', 0.5)))),
      ),
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-1`, () => {
        rebuildRead = true
        return HttpResponse.json(rebuild('failed', 0.5))
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '业务模型分配' }))
    expect(await screen.findByText('50%')).toBeVisible()
    expect(screen.getByRole('button', { name: '重试失败项' })).toBeEnabled()
    await waitFor(() => {
      expect(localStorage.getItem('question-bank:embedding-rebuild-id')).toBe('rebuild-1')
    })
    expect(rebuildRead).toBe(false)
  })

  it('delegates the embedding model contract to the configured provider model', async () => {
    let draftPayload: unknown = null
    server.use(
      http.post(`${BASE}/settings/model-bindings/question_embedding/drafts`, async ({ request }) => {
        draftPayload = await request.json()
        return HttpResponse.json({ ...failedBinding, status: 'draft' })
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '业务模型分配' }))
    const embedding = within(screen.getByRole('region', { name: '向量模型' }))
    await user.click(embedding.getByRole('button', { name: '更换模型' }))
    const drawer = within(await screen.findByRole('dialog', { name: '向量模型 · 更换模型' }))
    expect(drawer.queryByRole('textbox', { name: 'Embedding 模型' })).not.toBeInTheDocument()
    expect(drawer.queryByText('固定输出维度 1024', { exact: false })).not.toBeInTheDocument()
    await user.selectOptions(drawer.getByLabelText('模型'), embeddingModel.id)
    await user.click(drawer.getByRole('button', { name: '仅保存草稿' }))

    await waitFor(() => expect(draftPayload).toEqual({
      provider_id: 'provider-1',
      model_name: embeddingModel.id,
    }))
  })

  it('does not let a delayed local cache restore overwrite refreshed props', async () => {
    localStorage.setItem('question-bank:embedding-rebuild-id', 'rebuild-old')
    let restoreStarted = false
    server.use(
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-old`, async () => {
        restoreStarted = true
        await delay(100)
        return HttpResponse.json(rebuild('running', 0.8, 'rebuild-old'))
      }),
    )
    const onRefresh = vi.fn().mockResolvedValue(undefined)
    const { rerender } = render(
      <AssignmentPanel purposes={[bindingPurpose(null)]} providers={[provider]} onRefresh={onRefresh} />,
    )
    await waitFor(() => expect(restoreStarted).toBe(true))

    rerender(
      <AssignmentPanel purposes={[bindingPurpose(rebuild('failed', 0.3, 'rebuild-new'))]} providers={[provider]}
        onRefresh={onRefresh}
      />,
    )

    expect(await screen.findByText('30%')).toBeVisible()
    await delay(150)
    expect(screen.getByText('30%')).toBeVisible()
    expect(screen.queryByText('80%')).not.toBeInTheDocument()
    expect(localStorage.getItem('question-bank:embedding-rebuild-id')).toBe('rebuild-new')
  })

  it('does not let late older props replace a newer rebuild', async () => {
    const onRefresh = vi.fn().mockResolvedValue(undefined)
    const oldPurpose = bindingPurpose(rebuild('failed', 0.2, 'rebuild-old'))
    const { rerender } = render(
      <AssignmentPanel purposes={[oldPurpose]} providers={[provider]} onRefresh={onRefresh} />,
    )
    expect(screen.getByText('20%')).toBeVisible()

    rerender(
      <AssignmentPanel purposes={[bindingPurpose(rebuild('failed', 0.4, 'rebuild-new'))]} providers={[provider]}
        onRefresh={onRefresh}
      />,
    )
    expect(await screen.findByText('40%')).toBeVisible()

    rerender(<AssignmentPanel purposes={[oldPurpose]} providers={[provider]} onRefresh={onRefresh} />)
    await delay(0)
    expect(screen.getByText('40%')).toBeVisible()
    expect(screen.queryByText('20%')).not.toBeInTheDocument()
    expect(localStorage.getItem('question-bank:embedding-rebuild-id')).toBe('rebuild-new')
  })

  it('does not render review policy controls for a regular user', () => {
    renderWithAuth(<ReviewPolicySettings />, testRegularUser)

    expect(screen.getByRole('heading', { name: '无权访问' })).toBeVisible()
    expect(screen.queryByLabelText('自动入库最低置信度')).not.toBeInTheDocument()
  })

  it('toggles duplicate detection independently while preserving thresholds', async () => {
    let savedPayload: Record<string, unknown> | null = null
    server.use(
      http.put(`${BASE}/settings/review-policy`, async ({ request }) => {
        savedPayload = (await request.json()) as Record<string, unknown>
        return HttpResponse.json({ ...savedPayload, version: 2 })
      }),
    )
    const user = userEvent.setup()
    render(<ReviewPolicySettings />)

    const toggle = await screen.findByRole('checkbox', { name: /启用重复判定/ })
    expect(toggle).toBeChecked()
    expect(screen.getByLabelText('相似候选最低相似度')).toBeEnabled()
    expect(screen.getByLabelText('自动重复最低相似度')).toBeEnabled()

    await user.click(toggle)
    expect(toggle).not.toBeChecked()
    expect(screen.getByLabelText('相似候选最低相似度')).toBeDisabled()
    expect(screen.getByLabelText('自动重复最低相似度')).toBeDisabled()
    expect(screen.getByLabelText('相似候选最低相似度')).toHaveValue(0.92)
    expect(screen.getByLabelText('自动重复最低相似度')).toHaveValue(0.98)

    await user.click(screen.getByRole('button', { name: '保存策略' }))
    await waitFor(() => expect(savedPayload).not.toBeNull())
    expect(savedPayload).toMatchObject({
      version: 1,
      duplicate_detection_enabled: false,
      similar_candidate_threshold: 0.92,
      auto_duplicate_threshold: 0.98,
    })
    expect(await screen.findByText('当前版本 2')).toBeVisible()
  })

  it('restores a failed rebuild after remounting and exposes retry', async () => {
    localStorage.setItem('question-bank:embedding-rebuild-id', 'rebuild-1')
    let status = 'failed'
    let retryRequested = false
    server.use(
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-1`, () =>
        HttpResponse.json(rebuild(status, status === 'failed' ? 0.5 : 0.5)),
      ),
      http.post(`${BASE}/settings/embedding-rebuilds/rebuild-1/retry-failures`, () => {
        retryRequested = true
        status = 'queued'
        return HttpResponse.json(rebuild('queued', 0.5, 'rebuild-1', 1))
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '业务模型分配' }))
    expect(await screen.findByRole('heading', { name: '重新向量化 · Qwen3 Embedding' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: '重试失败项' }))

    await waitFor(() => expect(retryRequested).toBe(true))
    expect(screen.getByRole('button', { name: '取消重建' })).toBeEnabled()
  })

  it('retries polling after a transient status failure', async () => {
    localStorage.setItem('question-bank:embedding-rebuild-id', 'rebuild-1')
    let requestCount = 0
    server.use(
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-1`, () => {
        requestCount += 1
        if (requestCount === 2) {
          return HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'temporary' } }, { status: 500 })
        }
        return HttpResponse.json(rebuild(requestCount >= 3 ? 'completed' : 'running', requestCount >= 3 ? 1 : 0.4))
      }),
    )
    // 压缩两次轮询等待，仍检查实际调度的基础间隔和失败退避。
    const timers: Window = window
    const schedule = timers.setTimeout.bind(timers)
    const waits: number[] = []
    const timer = vi.spyOn(timers, 'setTimeout').mockImplementation((handler, delay, ...args) => {
      if (delay === 2000 || delay === 4000) {
        waits.push(delay)
        return schedule(handler, 10, ...args)
      }
      return schedule(handler, delay, ...args)
    })
    try {
      const user = userEvent.setup()
      render(<ModelServiceSettings />)
      await user.click(await screen.findByRole('button', { name: '业务模型分配' }))
      expect(await screen.findByText('100%')).toBeVisible()
      expect(requestCount).toBeGreaterThanOrEqual(3)
      expect(waits).toContain(2000)
      expect(waits).toContain(4000)
    } finally {
      timer.mockRestore()
    }
  })

  it('accepts worker-reset progress and terminal status from authoritative polling', async () => {
    let requestCount = 0
    server.use(
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-1`, () => {
        requestCount += 1
        return HttpResponse.json(
          requestCount === 1
            ? rebuild('running', 0)
            : rebuild('failed', 0),
        )
      }),
    )
    const view: { rerender: ReturnType<typeof render>['rerender'] | null } = {
      rerender: null,
    }
    const onRefresh = vi.fn(async () => {
      if (!view.rerender) throw new Error('view is not mounted')
      view.rerender(
        <AssignmentPanel purposes={[bindingPurpose(rebuild('running', 0.5))]} providers={[provider]}
          onRefresh={onRefresh}
        />,
      )
    })
    view.rerender = render(
      <AssignmentPanel purposes={[bindingPurpose(rebuild('running', 0.5))]} providers={[provider]}
        onRefresh={onRefresh}
      />,
    ).rerender

    expect(screen.getByText('50%')).toBeVisible()
    await waitFor(() => expect(requestCount).toBeGreaterThanOrEqual(2), { timeout: 5000 })
    // 单通道：仅 rebuild 进入终态时刷新一次 bindings，不再每轮 onRefresh。
    await waitFor(() => expect(onRefresh).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('button', { name: '重试失败项' })).toBeEnabled())
    expect(screen.getByText('0%')).toBeVisible()
    expect(screen.queryByText('50%')).not.toBeInTheDocument()
  }, 6500)

  it('accepts props when retry count starts a newer rebuild attempt', async () => {
    let rebuildRead = false
    server.use(
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-1`, () => {
        rebuildRead = true
        return HttpResponse.json(rebuild('failed', 0))
      }),
    )
    const user = userEvent.setup()
    const onRefresh = vi.fn().mockResolvedValue(undefined)
    const view = render(
      <AssignmentPanel purposes={[bindingPurpose(rebuild('failed', 0))]} providers={[provider]}
        onRefresh={onRefresh}
      />,
    )
    await user.click(screen.getByRole('button', { name: '刷新重建状态' }))
    await waitFor(() => expect(rebuildRead).toBe(true))

    view.rerender(
      <AssignmentPanel purposes={[bindingPurpose(rebuild('running', 0.2, 'rebuild-1', 1))]} providers={[provider]}
        onRefresh={onRefresh}
      />,
    )

    expect(await screen.findByText('20%')).toBeVisible()
    expect(screen.getByRole('button', { name: '取消重建' })).toBeEnabled()
  })

  it('does not let a deferred poll from an older retry overwrite newer props', async () => {
    let requestCount = 0
    const pollGate: { release: () => void } = { release: () => undefined }
    const pollReleased = new Promise<void>((resolve) => {
      pollGate.release = resolve
    })
    server.use(
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-1`, async () => {
        requestCount += 1
        await pollReleased
        return HttpResponse.json(rebuild('running', 0.8, 'rebuild-1', 0))
      }),
    )
    const onRefresh = vi.fn().mockResolvedValue(undefined)
    const view = render(
      <AssignmentPanel purposes={[bindingPurpose(rebuild('running', 0.1, 'rebuild-1', 0))]} providers={[provider]}
        onRefresh={onRefresh}
      />,
    )

    await waitFor(() => expect(requestCount).toBe(1), { timeout: 3000 })
    view.rerender(
      <AssignmentPanel purposes={[bindingPurpose(rebuild('running', 0.2, 'rebuild-1', 1))]} providers={[provider]}
        onRefresh={onRefresh}
      />,
    )
    expect(await screen.findByText('20%')).toBeVisible()

    pollGate.release()
    await delay(100)

    expect(screen.getByText('20%')).toBeVisible()
    expect(screen.queryByText('80%')).not.toBeInTheDocument()
    expect(onRefresh).not.toHaveBeenCalled()
  }, 4500)

  it('stops polling after an authoritative terminal response', async () => {
    let requestCount = 0
    server.use(
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-1`, () => {
        requestCount += 1
        return HttpResponse.json(rebuild('completed', 1))
      }),
    )
    const view: { rerender: ReturnType<typeof render>['rerender'] | null } = {
      rerender: null,
    }
    const onRefresh = vi.fn(async () => {
      view.rerender?.(
        <AssignmentPanel purposes={[bindingPurpose(rebuild('running', 0.4))]} providers={[provider]}
          onRefresh={onRefresh}
        />,
      )
    })
    view.rerender = render(
      <AssignmentPanel purposes={[bindingPurpose(rebuild('running', 0.4))]} providers={[provider]}
        onRefresh={onRefresh}
      />,
    ).rerender

    await waitFor(() => expect(screen.getByText('100%')).toBeVisible(), { timeout: 3000 })
    expect(requestCount).toBe(1)
    await delay(2200)

    expect(requestCount).toBe(1)
    expect(screen.getByText('100%')).toBeVisible()
  }, 5500)

  it('does not let an old poll response overwrite cancellation', async () => {
    localStorage.setItem('question-bank:embedding-rebuild-id', 'rebuild-1')
    let requestCount = 0
    server.use(
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-1`, async () => {
        requestCount += 1
        if (requestCount > 1) await delay(500)
        return HttpResponse.json(rebuild('running', requestCount > 1 ? 0.8 : 0.2))
      }),
      http.post(`${BASE}/settings/embedding-rebuilds/rebuild-1/cancel`, () =>
        HttpResponse.json(rebuild('cancelled', 0.2)),
      ),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '业务模型分配' }))
    expect(await screen.findByText('20%')).toBeVisible()
    await delay(2100)
    await user.click(screen.getByRole('button', { name: '取消重建' }))
    await delay(600)

    expect(screen.getByText('20%')).toBeVisible()
    expect(screen.queryByText('80%')).not.toBeInTheDocument()
  }, 6000)

  it('keeps the provider editor open when refresh fails after a successful save', async () => {
    let patched = false
    server.use(
      http.post(`${BASE}/settings/model-providers/discover-models`, () => new HttpResponse(null, { status: 503 })),
      http.patch(`${BASE}/settings/model-providers/provider-1`, () => {
        patched = true
        return HttpResponse.json({ ...provider, name: '新名称', version: 3 })
      }),
    )
    const user = userEvent.setup()
    const onRefresh = vi.fn().mockRejectedValueOnce(new Error('refresh failed')).mockResolvedValue(undefined)
    renderProviderTab(onRefresh)

    await user.click(screen.getByRole('button', { name: '编辑' }))
    const name = screen.getByLabelText('名称')
    await user.clear(name)
    await user.type(name, '新名称')
    await user.click(screen.getByRole('button', { name: '保存服务' }))

    expect(await screen.findByText('服务已保存，但配置列表刷新失败，请重新读取最新状态。')).toBeVisible()
    expect(patched).toBe(true)
    const dialog = within(screen.getByRole('dialog', { name: '编辑 AI 服务' }))
    expect(dialog.getByRole('button', { name: '保存服务' })).toBeDisabled()
    await user.click(dialog.getByRole('button', { name: '重新读取' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑 AI 服务' })).not.toBeInTheDocument())
    expect(onRefresh).toHaveBeenCalledTimes(2)
  })

  it('tests a saved provider from the list without sending the stored key', async () => {
    let testBody: unknown = null
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-1/test`, async ({ request }) => {
        testBody = await request.json()
        return HttpResponse.json({
          status: 'success',
          latency_ms: 342,
          tested_at: '2026-07-14T00:00:00Z',
          version: 2,
          probe_kind: 'embedding',
          purpose: 'question_embedding',
          model_name: embeddingModel.id,
          failure_reason: null,
        })
      }),
    )
    const user = userEvent.setup()
    renderProviderTab()

    await user.click(screen.getByRole('button', { name: '测试连接' }))

    expect(await screen.findByText(`连接成功 · embedding · ${embeddingModel.id} · 342 ms`)).toBeVisible()
    expect(testBody).toEqual({ version: 2 })
    expect(screen.queryByDisplayValue('sk-secret-value')).not.toBeInTheDocument()
  })

  it('allows selecting a specific model when testing a multi-model provider', async () => {
    let testBody: unknown = null
    const chatModel: ModelProviderModelDto = {
      ...embeddingModel,
      id: 'qwen-max',
      display_name: 'Qwen Max',
      supports_chat: true,
      supports_embeddings: false,
    }
    const multiProvider: ModelProviderDto = {
      ...provider,
      models: [chatModel, embeddingModel],
    }
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-1/test`, async ({ request }) => {
        testBody = await request.json()
        return HttpResponse.json({
          status: 'success',
          latency_ms: 120,
          tested_at: '2026-07-14T00:00:00Z',
          version: 3,
          probe_kind: 'embedding',
          purpose: null,
          model_name: embeddingModel.id,
          failure_reason: null,
        })
      }),
    )
    const user = userEvent.setup()
    render(
      <ProviderTab
        providers={[multiProvider]}
        boundProviderIds={new Set()}
        protectedProviderIds={new Set()}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    await user.selectOptions(screen.getByLabelText('硅基流动测试模型'), embeddingModel.id)
    await user.click(screen.getByRole('button', { name: '测试连接' }))

    expect(await screen.findByText(`连接成功 · embedding · ${embeddingModel.id} · 120 ms`)).toBeVisible()
    expect(testBody).toEqual({ version: 2, model_name: embeddingModel.id })
  })

  it('explains an embedding capability failure without echoing raw dimensions', async () => {
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-1/test`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'BINDING_FAILED',
              message: 'dimension mismatch',
              details: {
                status: 'failed',
                probe_kind: 'embedding',
                model_name: 'some/768-dim-model',
                failure_reason: 'invalid_embedding_response',
              },
            },
          },
          { status: 422 },
        ),
      ),
    )
    const user = userEvent.setup()
    renderProviderTab()

    await user.click(screen.getByRole('button', { name: '测试连接' }))

    expect(await screen.findByText('向量响应不可用，请确认模型能力与维度。')).toBeVisible()
    expect(screen.queryByText(/期望 1024，实际 768/)).not.toBeInTheDocument()
  })

  it('enables a disabled provider and shows exact blocking purposes with tab navigation', async () => {
    let enableBody: unknown = null
    const disabledProvider: ModelProviderDto = {
      ...provider,
      id: 'provider-disabled',
      name: 'cline pass',
      enabled: false,
      connection_status: 'failed',
      version: 25,
    }
    server.use(
      http.post(`${BASE}/settings/model-providers/provider-disabled/enable`, async ({ request }) => {
        enableBody = await request.json()
        return HttpResponse.json({ ...disabledProvider, enabled: true, version: 26 })
      }),
    )
    const onSelectTab = vi.fn()
    const onRefresh = vi.fn().mockResolvedValue(undefined)
    const user = userEvent.setup()
    render(
      <ProviderTab
        providers={[disabledProvider]}
        boundProviderIds={new Set(['provider-disabled'])}
        protectedProviderIds={new Set()}
        providerBindings={new Map([
          ['provider-disabled', {
            protectedPurposes: [],
            historicalPurposes: ['question_extract_vision', 'question_review'],
            allPurposes: ['question_extract_vision', 'question_review'],
          }],
        ])}
        onSelectTab={onSelectTab}
        onRefresh={onRefresh}
      />,
    )

    expect(screen.getByText('连接测试失败')).toBeVisible()
    expect(screen.queryByText('处理失败')).not.toBeInTheDocument()
    expect(screen.getByText(/删除前需先清理绑定：视觉识别模型、一次审核模型（均为未生效配置）/)).toBeVisible()
    expect(screen.getByRole('button', { name: '删除' })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: '前往视觉识别模型' }))
    expect(onSelectTab).toHaveBeenCalledWith('question_extract_vision')

    await user.click(screen.getByRole('button', { name: '启用' }))
    await user.click(await screen.findByRole('button', { name: '确认启用' }))

    await waitFor(() => expect(enableBody).toEqual({ version: 25 }))
    expect(await screen.findByText('服务已启用。')).toBeVisible()
    expect(onRefresh).toHaveBeenCalled()
  })

  it('identifies the configured provider and prevents resuming a paused vector role when the provider is disabled', () => {
    const disabledProvider: ModelProviderDto = { ...provider, enabled: false }
    render(
      <AssignmentPanel purposes={[bindingPurpose(null, { ...activeBinding, enabled: false })]} providers={[disabledProvider]}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    const embedding = within(screen.getByRole('region', { name: '向量模型' }))
    expect(embedding.getByText('Qwen3 Embedding')).toBeVisible()
    expect(embedding.getByText(/硅基流动/)).toBeVisible()
    expect(embedding.getByText('已停用')).toBeVisible()
    expect(embedding.getByRole('button', { name: '恢复启用' })).toBeDisabled()
  })


})

function renderProviderTab(onRefresh: () => Promise<void> = vi.fn().mockResolvedValue(undefined)) {
  return render(
    <ProviderTab
      providers={[provider]}
      boundProviderIds={new Set()}
      protectedProviderIds={new Set()}
      onRefresh={onRefresh}
    />,
  )
}

function bindingPurpose(
  latestRebuild: ReturnType<typeof rebuild> | null,
  active: ModelBindingDto = activeBinding,
): ModelBindingPurposeDto {
  return modelBindingPurpose('question_embedding', [failedBinding, active], latestRebuild)
}

function rebuild(status: string, progress: number, id = 'rebuild-1', retryCount = 0) {
  return {
    id, old_binding_id: 'binding-active', new_binding_id: 'binding-failed',
    status, total_count: 10, processed_count: Math.round(progress * 10), failed_count: status === 'failed' ? 1 : 0,
    progress, current_error: status === 'failed' ? 'one item failed' : null,
    cancel_requested: false, retry_count: retryCount, started_at: '2026-07-14T00:00:00Z',
    completed_at: ['completed', 'cancelled'].includes(status) ? '2026-07-14T00:01:00Z' : null,
  }
}
