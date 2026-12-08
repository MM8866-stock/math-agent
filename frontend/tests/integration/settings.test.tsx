// 模块职责：前端自动化测试（frontend/tests/integration/settings.test.tsx）。

import { screen, waitFor } from '@testing-library/react'
import { renderAsAdministrator as render, renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { EmbeddingTab } from '@/features/settings/EmbeddingTab'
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
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const embeddingModel: ModelProviderModelDto = {
  id: 'Qwen/Qwen3-Embedding-8B',
  display_name: 'Qwen3 Embedding',
  alias: null,
  context_window: 8192,
  max_output_tokens: 0,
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
      HttpResponse.json([bindingPurpose(null)]),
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

    expect(await screen.findByRole('heading', { name: '服务商连接' })).toBeVisible()
    expect(screen.getByText('连接正常')).toBeVisible()
    expect(screen.getByTitle('已连通 1/1 个服务商')).toBeVisible()
    expect(screen.getByLabelText('连接正常')).toBeInTheDocument()
    expect(screen.queryByDisplayValue('sk-secret-value')).not.toBeInTheDocument()
  })

  it('does not mark paused active bindings as ready in the readiness checklist', async () => {
    const pausedActive: ModelBindingDto = { ...activeBinding, enabled: false }
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json([bindingPurpose(null, pausedActive)]),
      ),
    )

    render(<ModelServiceSettings />)

    expect(await screen.findByTitle('当前配置已停用（影响导入查重）')).toBeVisible()
    expect(screen.getByText('已停用')).toBeVisible()
  })

  it('requires all three core crop vision bindings and exposes missing items on readiness pills', async () => {
    const visionModel: ModelProviderModelDto = {
      ...embeddingModel,
      id: 'qwen-vl-max',
      display_name: 'Qwen VL Max',
      supports_chat: true,
      supports_embeddings: false,
      supports_images: true,
    }
    const layoutBinding: ModelBindingDto = {
      ...activeBinding,
      id: 'binding-layout',
      purpose: 'question_layout',
      model_name: 'qwen-vl-max',
    }
    const visionBinding: ModelBindingDto = {
      ...activeBinding,
      id: 'binding-vision',
      purpose: 'question_extract_vision',
      model_name: 'qwen-vl-max',
    }
    server.use(
      http.get(`${BASE}/settings/model-providers`, () =>
        HttpResponse.json([{ ...provider, models: [embeddingModel, visionModel] }]),
      ),
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json([
          bindingPurpose(null),
          { purpose: 'question_layout', active: layoutBinding, ready: null, draft: null, versions: [layoutBinding], latest_rebuild: null },
          { purpose: 'question_extract_vision', active: visionBinding, ready: null, draft: null, versions: [visionBinding], latest_rebuild: null },
        ]),
      ),
    )

    render(<ModelServiceSettings />)

    expect(await screen.findByText('缺审核')).toBeVisible()
    expect(screen.getByText('已就绪')).toBeVisible()
  })

  it('keeps the current embedding configuration visible while another version failed', async () => {
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '题目向量' }))
    expect(await screen.findByText('当前使用')).toBeVisible()
    expect(screen.getByText('失败')).toBeVisible()
    expect(screen.queryByText('当前检索仍使用原配置')).not.toBeInTheDocument()
  })

  it('does not claim that search remains available while repair is quarantined', async () => {
    const quarantined: ModelBindingDto = { ...activeBinding, namespace_state: 'quarantined' }
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json([bindingPurpose(rebuild('failed', 0.5), quarantined)]),
      ),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '题目向量' }))
    expect(await screen.findByText('当前使用')).toBeVisible()
    expect(screen.queryByText('当前检索仍使用原配置')).not.toBeInTheDocument()
    expect(screen.queryByText('检索保持暂停，请重试修复任务。')).not.toBeInTheDocument()
  })

  it('restores the latest rebuild from the server for another administrator', async () => {
    let rebuildRead = false
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json([bindingPurpose(rebuild('failed', 0.5))]),
      ),
      http.get(`${BASE}/settings/embedding-rebuilds/rebuild-1`, () => {
        rebuildRead = true
        return HttpResponse.json(rebuild('failed', 0.5))
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '题目向量' }))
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
      http.post(`${BASE}/settings/model-bindings/question-embedding/drafts`, async ({ request }) => {
        draftPayload = await request.json()
        return HttpResponse.json({ ...failedBinding, status: 'draft' })
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '题目向量' }))
    await user.click(await screen.findByRole('button', { name: '添加配置' }))
    const drawer = await screen.findByRole('dialog', { name: '添加题目向量配置' })
    expect(screen.queryByRole('textbox', { name: 'Embedding 模型' })).not.toBeInTheDocument()
    expect(screen.queryByText('固定输出维度 1024', { exact: false })).not.toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('题目向量模型'), embeddingModel.id)
    const submitButtons = screen.getAllByRole('button', { name: '添加配置' })
    await user.click(submitButtons[submitButtons.length - 1])
    void drawer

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
      <EmbeddingTab purpose={bindingPurpose(null)} providers={[provider]} onRefresh={onRefresh} />,
    )
    await waitFor(() => expect(restoreStarted).toBe(true))

    rerender(
      <EmbeddingTab
        purpose={bindingPurpose(rebuild('failed', 0.3, 'rebuild-new'))}
        providers={[provider]}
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
      <EmbeddingTab purpose={oldPurpose} providers={[provider]} onRefresh={onRefresh} />,
    )
    expect(screen.getByText('20%')).toBeVisible()

    rerender(
      <EmbeddingTab
        purpose={bindingPurpose(rebuild('failed', 0.4, 'rebuild-new'))}
        providers={[provider]}
        onRefresh={onRefresh}
      />,
    )
    expect(await screen.findByText('40%')).toBeVisible()

    rerender(<EmbeddingTab purpose={oldPurpose} providers={[provider]} onRefresh={onRefresh} />)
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

    await user.click(await screen.findByRole('button', { name: '题目向量' }))
    expect(await screen.findByText('重新向量化')).toBeVisible()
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
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '题目向量' }))
    expect(await screen.findByText('重新向量化')).toBeVisible()
    await waitFor(() => expect(requestCount).toBeGreaterThanOrEqual(3), { timeout: 6500 })
    expect(screen.getByText('100%')).toBeVisible()
  }, 8000)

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
        <EmbeddingTab
          purpose={bindingPurpose(rebuild('running', 0.5))}
          providers={[provider]}
          onRefresh={onRefresh}
        />,
      )
    })
    view.rerender = render(
      <EmbeddingTab
        purpose={bindingPurpose(rebuild('running', 0.5))}
        providers={[provider]}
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
      <EmbeddingTab
        purpose={bindingPurpose(rebuild('failed', 0))}
        providers={[provider]}
        onRefresh={onRefresh}
      />,
    )
    await user.click(screen.getByRole('button', { name: '刷新重建状态' }))
    await waitFor(() => expect(rebuildRead).toBe(true))

    view.rerender(
      <EmbeddingTab
        purpose={bindingPurpose(rebuild('running', 0.2, 'rebuild-1', 1))}
        providers={[provider]}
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
      <EmbeddingTab
        purpose={bindingPurpose(rebuild('running', 0.1, 'rebuild-1', 0))}
        providers={[provider]}
        onRefresh={onRefresh}
      />,
    )

    await waitFor(() => expect(requestCount).toBe(1), { timeout: 3000 })
    view.rerender(
      <EmbeddingTab
        purpose={bindingPurpose(rebuild('running', 0.2, 'rebuild-1', 1))}
        providers={[provider]}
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
        <EmbeddingTab
          purpose={bindingPurpose(rebuild('running', 0.4))}
          providers={[provider]}
          onRefresh={onRefresh}
        />,
      )
    })
    view.rerender = render(
      <EmbeddingTab
        purpose={bindingPurpose(rebuild('running', 0.4))}
        providers={[provider]}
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

    await user.click(await screen.findByRole('button', { name: '题目向量' }))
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
    const onRefresh = vi.fn().mockRejectedValue(new Error('refresh failed'))
    renderProviderTab(onRefresh)

    await user.click(screen.getByRole('button', { name: '编辑' }))
    const name = screen.getByLabelText('名称')
    await user.clear(name)
    await user.type(name, '新名称')
    await user.click(screen.getByRole('button', { name: '保存服务' }))

    expect(await screen.findByText('服务已保存，但配置列表刷新失败，请刷新页面确认最新状态。')).toBeVisible()
    expect(patched).toBe(true)
    expect(onRefresh).toHaveBeenCalled()
    expect(screen.getByRole('heading', { name: '编辑 AI 服务' })).toBeVisible()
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
            historicalPurposes: ['question_layout', 'question_review'],
            allPurposes: ['question_layout', 'question_review'],
          }],
        ])}
        onSelectTab={onSelectTab}
        onRefresh={onRefresh}
      />,
    )

    expect(screen.getByText('连接测试失败')).toBeVisible()
    expect(screen.queryByText('处理失败')).not.toBeInTheDocument()
    expect(screen.getByText(/删除前需先清理绑定：题目定位模型、审核模型（均为已停用历史配置）/)).toBeVisible()
    expect(screen.getByRole('button', { name: '删除' })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: '前往裁剪模型' }))
    expect(onSelectTab).toHaveBeenCalledWith('crop')

    await user.click(screen.getByRole('button', { name: '启用' }))
    await user.click(await screen.findByRole('button', { name: '确认启用' }))

    await waitFor(() => expect(enableBody).toEqual({ version: 25 }))
    expect(await screen.findByText('服务已启用。')).toBeVisible()
    expect(onRefresh).toHaveBeenCalled()
  })

  it('shows provider name and disabled badge on embedding binding rows', async () => {
    const disabledProvider: ModelProviderDto = { ...provider, enabled: false }
    render(
      <EmbeddingTab
        purpose={bindingPurpose(null, { ...activeBinding, enabled: false })}
        providers={[disabledProvider]}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    expect(screen.getAllByText('服务商已停用').length).toBeGreaterThan(0)
    expect(screen.getAllByText(/硅基流动 · 配置版本/).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: '启用' })).toBeDisabled()
  })

  it('opens price dialog directly from provider card model pill', async () => {
    let pricePayload: unknown = null
    const pricedProvider: ModelProviderDto = {
      ...provider,
      models: [{ ...embeddingModel, provider_model_id: 'pm-1' }],
    }
    server.use(
      http.put(`${BASE}/settings/model-prices/pm-1`, async ({ request }) => {
        pricePayload = await request.json()
        return HttpResponse.json({
          provider_model_id: 'pm-1',
          input_price: '0.50',
          output_price: '1.50',
          price_updated_at: '2026-07-14T00:00:00Z',
          backfilled: 0,
        })
      }),
    )
    const user = userEvent.setup()
    const onRefresh = vi.fn().mockResolvedValue(undefined)
    render(
      <ProviderTab
        providers={[pricedProvider]}
        boundProviderIds={new Set()}
        protectedProviderIds={new Set()}
        onRefresh={onRefresh}
      />,
    )

    await user.click(screen.getByRole('button', { name: /Qwen3 Embedding.*设置单价/ }))
    await user.type(screen.getByLabelText('输入单价'), '0.50')
    await user.type(screen.getByLabelText('输出单价'), '1.50')
    await user.click(screen.getByRole('button', { name: '保存' }))

    await waitFor(() => expect(pricePayload).toMatchObject({
      input_price: '0.50',
      output_price: '1.50',
      backfill_unpriced: true,
    }))
    expect(await screen.findByText(`已更新 ${embeddingModel.id} 的单价配置。`)).toBeVisible()
    expect(onRefresh).toHaveBeenCalled()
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
  return {
    purpose: 'question_embedding',
    active,
    ready: null,
    draft: failedBinding,
    versions: [failedBinding, active],
    latest_rebuild: latestRebuild,
  }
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
