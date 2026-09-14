import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { EmbeddingTab } from '@/features/settings/EmbeddingTab'
import { ModelServiceSettings } from '@/features/settings/ModelServiceSettings'
import { ProviderTab } from '@/features/settings/ProviderTab'
import { ReviewPolicySettings } from '@/features/settings/ReviewPolicySettings'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1'
const provider = {
  id: 'provider-1',
  name: '硅基流动',
  provider_type: 'siliconflow',
  api_url: 'https://api.siliconflow.cn/v1',
  enabled: true,
  has_api_key: true,
  key_mask: '****1234',
  connection_status: 'succeeded',
  last_connection_tested_at: '2026-07-14T00:00:00Z',
  version: 2,
  created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:00Z',
}
const parameters = {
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
        similar_candidate_threshold: 0.92,
        auto_duplicate_threshold: 0.98,
      }),
    ),
  )
})

describe('administrator settings', () => {
  it('never renders the saved provider key', async () => {
    render(<ModelServiceSettings />)

    expect(await screen.findByText('密钥已配置 · ****1234')).toBeVisible()
    expect(screen.queryByDisplayValue('sk-secret-value')).not.toBeInTheDocument()
  })

  it('keeps old embedding configuration active while rebuild fails', async () => {
    render(<ModelServiceSettings />)

    expect(await screen.findByText('已生效')).toBeVisible()
    expect(screen.getByText('重建失败')).toBeVisible()
    expect(screen.getByText('当前检索仍使用原配置')).toBeVisible()
  })

  it('does not claim that search remains available while repair is quarantined', async () => {
    const quarantined = { ...activeBinding, namespace_state: 'quarantined' as const }
    server.use(
      http.get(`${BASE}/settings/model-bindings`, () =>
        HttpResponse.json([bindingPurpose(rebuild('failed', 0.5), quarantined)]),
      ),
    )

    render(<ModelServiceSettings />)

    expect(await screen.findByText('隔离中')).toBeVisible()
    expect(screen.getByText('检索保持暂停，请重试修复任务。')).toBeVisible()
    expect(screen.queryByText('当前检索仍使用原配置')).not.toBeInTheDocument()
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
    render(<ModelServiceSettings />)

    expect(await screen.findByText('50%')).toBeVisible()
    expect(screen.getByRole('button', { name: '重试失败项' })).toBeEnabled()
    await waitFor(() => {
      expect(localStorage.getItem('question-bank:embedding-rebuild-id')).toBe('rebuild-1')
    })
    expect(rebuildRead).toBe(false)
  })

  it('delegates the embedding model contract to backend defaults', async () => {
    let draftPayload: unknown = null
    server.use(
      http.post(`${BASE}/settings/model-bindings/question-embedding/drafts`, async ({ request }) => {
        draftPayload = await request.json()
        return HttpResponse.json({ ...failedBinding, status: 'draft' })
      }),
    )
    const user = userEvent.setup()
    render(<ModelServiceSettings />)

    await user.click(await screen.findByRole('button', { name: '编辑配置' }))
    expect(screen.queryByRole('textbox', { name: 'Embedding 模型' })).not.toBeInTheDocument()
    expect(screen.queryByText('固定输出维度 1024', { exact: false })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '保存草稿' }))

    await waitFor(() => expect(draftPayload).toEqual({
      provider_id: 'provider-1',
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
    render(<ReviewPolicySettings user={{ name: '普通用户', role: 'user' }} />)

    expect(screen.getByRole('heading', { name: '无权访问' })).toBeVisible()
    expect(screen.queryByLabelText('自动入库最低置信度')).not.toBeInTheDocument()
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
    render(<ModelServiceSettings />)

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
    let releasePoll: (() => void) | null = null
    const pollReleased = new Promise<void>((resolve) => {
      releasePoll = resolve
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

    releasePoll?.()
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

    expect(await screen.findByText('20%')).toBeVisible()
    await delay(2100)
    await user.click(screen.getByRole('button', { name: '取消重建' }))
    await delay(600)

    expect(screen.getByText('20%')).toBeVisible()
    expect(screen.queryByText('80%')).not.toBeInTheDocument()
  }, 6000)

  it('reports a successful provider mutation separately from refresh failure', async () => {
    server.use(
      http.patch(`${BASE}/settings/model-providers/provider-1`, () =>
        HttpResponse.json({ ...provider, name: '新名称', version: 3 }),
      ),
    )
    const user = userEvent.setup()
    const onRefresh = vi.fn().mockRejectedValue(new Error('refresh failed'))
    render(<ProviderTab providers={[provider]} boundProviderIds={new Set()} onRefresh={onRefresh} />)

    await user.click(screen.getByRole('button', { name: '编辑' }))
    await user.clear(screen.getByLabelText('显示名称'))
    await user.type(screen.getByLabelText('显示名称'), '新名称')
    await user.click(screen.getByRole('button', { name: '保存' }))

    expect(await screen.findByText('服务商信息已更新。')).toBeVisible()
    expect(screen.getByText('操作已完成，但服务商列表刷新失败，请刷新页面确认最新状态。')).toBeVisible()
    expect(screen.queryByRole('heading', { name: /编辑/ })).not.toBeInTheDocument()
  })

  it('probes the draft provider with the model typed into the form', async () => {
    let probePayload: unknown = null
    server.use(
      http.post(`${BASE}/settings/model-providers/probe`, async ({ request }) => {
        probePayload = await request.json()
        return HttpResponse.json({
          status: 'success',
          latency_ms: 342,
          tested_at: '2026-07-14T00:00:00Z',
          expected_dimension: 1024,
          response_dimension: 1024,
          response_model: 'BAAI/bge-m3',
          failure_reason: null,
        })
      }),
    )
    const user = userEvent.setup()
    render(
      <ProviderTab
        providers={[provider]}
        boundProviderIds={new Set()}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    await user.type(screen.getByLabelText('显示名称'), '本地嵌入')
    await user.type(screen.getByLabelText('API 地址'), 'https://api.example.com/v1')
    await user.type(screen.getByLabelText('API Key'), 'sk-test-key-1234')
    await user.type(screen.getByLabelText('模型'), 'BAAI/bge-m3')
    // 列表行里也有「测试连接」，这里限定在新增表单内。
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))

    expect(await screen.findByText(/连接成功/)).toBeVisible()
    expect(probePayload).toEqual({
      api_url: 'https://api.example.com/v1',
      api_key: 'sk-test-key-1234',
      model_name: 'BAAI/bge-m3',
    })
  })

  it('ignores a stale probe success after the model input changed', async () => {
    // model-A 的响应在输入改成 model-B 之后才回来，不能显示成 B 的结论。
    const gate = deferred()
    const requested: string[] = []
    server.use(
      http.post(`${BASE}/settings/model-providers/probe`, async ({ request }) => {
        const body = (await request.json()) as { model_name: string }
        requested.push(body.model_name)
        if (body.model_name === 'model-A') await gate.promise
        return HttpResponse.json(probeSuccess(body.model_name))
      }),
    )
    const user = userEvent.setup()
    renderProviderTab()

    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    await user.type(screen.getByLabelText('API 地址'), 'https://api.example.com/v1')
    await user.type(screen.getByLabelText('API Key'), 'sk-test-key-1234')
    await user.type(screen.getByLabelText('模型'), 'model-A')
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))
    await waitFor(() => expect(requested).toEqual(['model-A']))

    // 在途期间改成 model-B，然后放行迟到的 model-A 响应。
    await user.clear(screen.getByLabelText('模型'))
    await user.type(screen.getByLabelText('模型'), 'model-B')
    const completed = responsesCompleted(1)
    gate.resolve()
    await settleResponses(completed)

    // 旧响应的回调此刻确定已执行过，负断言才有意义。
    expect(within(addFormSection()).queryByRole('status')).not.toBeInTheDocument()
    expect(screen.queryByText(/上游返回 model-A/)).not.toBeInTheDocument()
    expect(screen.queryByText(/连接成功/)).not.toBeInTheDocument()
    // 迟到那一轮的 finally 也不能把按钮从「测试中」改回来之外的状态搞乱。
    expect(within(addFormSection()).getByRole('button', { name: '测试连接' })).toBeEnabled()
  })

  it('ignores a stale probe error after the form changed', async () => {
    const gate = deferred()
    server.use(
      http.post(`${BASE}/settings/model-providers/probe`, async ({ request }) => {
        const body = (await request.json()) as { model_name: string }
        if (body.model_name === 'model-A') {
          await gate.promise
          return HttpResponse.json({ error: { message: '旧的探测失败' } }, { status: 500 })
        }
        return HttpResponse.json(probeSuccess(body.model_name))
      }),
    )
    const user = userEvent.setup()
    renderProviderTab()

    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    await user.type(screen.getByLabelText('API 地址'), 'https://api.example.com/v1')
    await user.type(screen.getByLabelText('API Key'), 'sk-test-key-1234')
    await user.type(screen.getByLabelText('模型'), 'model-A')
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))
    await waitFor(() =>
      expect(within(addFormSection()).getByRole('button', { name: '测试中' })).toBeDisabled(),
    )

    await user.clear(screen.getByLabelText('模型'))
    await user.type(screen.getByLabelText('模型'), 'model-B')
    // 先确保旧的 500 响应已经发完并跑过 catch 分支，再验证它没留下 alert。
    const staleFailed = responsesCompleted(1)
    gate.resolve()
    await settleResponses(staleFailed)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    // 新一轮探测正常完成，旧错误既不显示也不阻断新结论。
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))
    expect(await screen.findByText(/上游返回 model-B/)).toBeVisible()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('does not backfill a stale probe result after cancel and reopen', async () => {
    const gate = deferred()
    server.use(
      http.post(`${BASE}/settings/model-providers/probe`, async ({ request }) => {
        const body = (await request.json()) as { model_name: string }
        if (body.model_name === 'model-A') await gate.promise
        return HttpResponse.json(probeSuccess(body.model_name))
      }),
    )
    const user = userEvent.setup()
    renderProviderTab()

    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    await user.type(screen.getByLabelText('API 地址'), 'https://api.example.com/v1')
    await user.type(screen.getByLabelText('API Key'), 'sk-test-key-1234')
    await user.type(screen.getByLabelText('模型'), 'model-A')
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))
    await waitFor(() =>
      expect(within(addFormSection()).getByRole('button', { name: '测试中' })).toBeDisabled(),
    )

    // 取消并重新打开表单后，迟到的 model-A 结果不能回填到空表单上。
    await user.click(within(addFormSection()).getByRole('button', { name: '取消' }))
    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    const staleSettled = responsesCompleted(1)
    gate.resolve()
    await settleResponses(staleSettled)

    expect(within(addFormSection()).queryByRole('status')).not.toBeInTheDocument()
    expect(screen.queryByText(/上游返回 model-A/)).not.toBeInTheDocument()
    expect(screen.getByLabelText('模型')).toHaveValue('')
    // 重新打开的表单不应停留在「测试中」。
    expect(within(addFormSection()).getByRole('button', { name: '测试连接' })).toBeEnabled()
  })

  it('shows the latest probe result and clears loading after a stale round', async () => {
    const gate = deferred()
    server.use(
      http.post(`${BASE}/settings/model-providers/probe`, async ({ request }) => {
        const body = (await request.json()) as { model_name: string }
        if (body.model_name === 'model-A') await gate.promise
        return HttpResponse.json(probeSuccess(body.model_name))
      }),
    )
    const user = userEvent.setup()
    renderProviderTab()

    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    await user.type(screen.getByLabelText('API 地址'), 'https://api.example.com/v1')
    await user.type(screen.getByLabelText('API Key'), 'sk-test-key-1234')
    await user.type(screen.getByLabelText('模型'), 'model-A')
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))
    await waitFor(() =>
      expect(within(addFormSection()).getByRole('button', { name: '测试中' })).toBeDisabled(),
    )

    await user.clear(screen.getByLabelText('模型'))
    await user.type(screen.getByLabelText('模型'), 'model-B')
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))

    expect(await screen.findByText(/上游返回 model-B/)).toBeVisible()
    // 迟到的 model-A 回来后不得覆盖 model-B 的结论，也不得重新点亮 loading。
    const staleSettled = responsesCompleted(1)
    gate.resolve()
    await settleResponses(staleSettled)

    expect(screen.getByText(/上游返回 model-B/)).toBeVisible()
    expect(screen.queryByText(/上游返回 model-A/)).not.toBeInTheDocument()
    expect(within(addFormSection()).getByRole('button', { name: '测试连接' })).toBeEnabled()
  })

  it('keeps the newer probe loading when only the stale round settles', async () => {
    // 精确验证旧 finally：A 未完成时发起 B，先只放行 A。
    // 旧 finally 如果无条件 setProbing(false)，B 的「测试中」会被提前关掉。
    const gateA = deferred()
    const gateB = deferred()
    server.use(
      http.post(`${BASE}/settings/model-providers/probe`, async ({ request }) => {
        const body = (await request.json()) as { model_name: string }
        await (body.model_name === 'model-A' ? gateA.promise : gateB.promise)
        return HttpResponse.json(probeSuccess(body.model_name))
      }),
    )
    const user = userEvent.setup()
    renderProviderTab()

    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    await user.type(screen.getByLabelText('API 地址'), 'https://api.example.com/v1')
    await user.type(screen.getByLabelText('API Key'), 'sk-test-key-1234')
    await user.type(screen.getByLabelText('模型'), 'model-A')
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))
    await waitFor(() =>
      expect(within(addFormSection()).getByRole('button', { name: '测试中' })).toBeDisabled(),
    )

    // 改成 model-B 并发起 B；两轮都还挂着。
    await user.clear(screen.getByLabelText('模型'))
    await user.type(screen.getByLabelText('模型'), 'model-B')
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))
    await waitFor(() =>
      expect(within(addFormSection()).getByRole('button', { name: '测试中' })).toBeDisabled(),
    )

    // 只结束 A：B 仍在途，loading 必须保持。
    const staleSettled = responsesCompleted(1)
    gateA.resolve()
    await settleResponses(staleSettled)

    expect(within(addFormSection()).getByRole('button', { name: '测试中' })).toBeDisabled()
    expect(screen.queryByText(/上游返回 model-A/)).not.toBeInTheDocument()
    expect(within(addFormSection()).queryByRole('status')).not.toBeInTheDocument()

    // 再结束 B：显示 B 的结论并结束 loading。
    const currentSettled = responsesCompleted(1)
    gateB.resolve()
    await settleResponses(currentSettled)

    expect(screen.getByText(/上游返回 model-B/)).toBeVisible()
    expect(within(addFormSection()).getByRole('button', { name: '测试连接' })).toBeEnabled()
  })

  it('shows the real dimension when the model does not match it', async () => {
    server.use(
      http.post(`${BASE}/settings/model-providers/probe`, () =>
        HttpResponse.json({
          status: 'failed',
          latency_ms: 120,
          tested_at: '2026-07-14T00:00:00Z',
          expected_dimension: 1024,
          response_dimension: 768,
          response_model: 'some/768-dim-model',
          failure_reason: 'invalid_embedding_response',
        }),
      ),
    )
    const user = userEvent.setup()
    render(
      <ProviderTab
        providers={[provider]}
        boundProviderIds={new Set()}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
      />,
    )

    await user.click(screen.getByRole('button', { name: '添加服务商' }))
    await user.type(screen.getByLabelText('API 地址'), 'https://api.example.com/v1')
    await user.type(screen.getByLabelText('API Key'), 'sk-test-key-1234')
    await user.type(screen.getByLabelText('模型'), 'some/768-dim-model')
    await user.click(within(addFormSection()).getByRole('button', { name: '测试连接' }))

    expect(await screen.findByText(/期望 1024，实际 768/)).toBeVisible()
  })
})

function addFormSection(): HTMLElement {
  const heading = screen.getByRole('heading', { name: '添加服务商' })
  const section = heading.closest('section')
  if (!section) throw new Error('add provider form section is not mounted')
  return section
}

function renderProviderTab() {
  return render(
    <ProviderTab
      providers={[provider]}
      boundProviderIds={new Set()}
      onRefresh={vi.fn().mockResolvedValue(undefined)}
    />,
  )
}

// 手动放行的 promise：用来把一轮探测卡在在途状态，再在表单变更后放行。
function deferred() {
  let resolve = () => {}
  const promise = new Promise<void>((resolveFn) => {
    resolve = resolveFn
  })
  return { promise, resolve: () => resolve() }
}

// 订阅 MSW 的响应下发事件，必须在放行 gate 之前调用。
// 「没有旧结果」是负断言，如果不等旧响应真正发完就断言，可能在回调还没跑时
// 就通过了，测不出迟到覆盖。
function responsesCompleted(count: number): Promise<void> {
  let remaining = count
  return new Promise<void>((resolve) => {
    const listener = () => {
      remaining -= 1
      if (remaining > 0) return
      server.events.removeListener('response:mocked', listener)
      resolve()
    }
    server.events.on('response:mocked', listener)
  })
}

// 等旧响应发完，再把 axios 与 React 的微任务队列排空，
// 确保那一轮的 success/error/finally 回调都已经执行过。
async function settleResponses(completed: Promise<void>) {
  await completed
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
    await Promise.resolve()
  })
}

function probeSuccess(responseModel: string) {
  return {
    status: 'success',
    latency_ms: 120,
    tested_at: '2026-07-14T00:00:00Z',
    expected_dimension: 1024,
    response_dimension: 1024,
    response_model: responseModel,
    failure_reason: null,
  }
}

function bindingPurpose(
  latestRebuild: ReturnType<typeof rebuild> | null,
  active = activeBinding,
) {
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
