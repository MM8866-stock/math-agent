// 模块职责：前端业务功能模块（frontend/src/features/settings/ProviderTab.tsx）。

'use client'

import { useMemo, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  deleteModelProvider,
  disableModelProvider,
  testModelProvider,
  type ModelBindingDto,
  type ModelProviderDto,
  type ModelProviderTestFailureDetails,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { PURPOSE_ORDER, toProviderView, toPurposeLabel } from '@/lib/view-models/settings'

import { ProviderSetupDialog } from './ProviderSetupDialog'

interface ProviderTabProps {
  providers: ModelProviderDto[]
  boundProviderIds: Set<string>
  protectedProviderIds: Set<string>
  bindings: ModelBindingDto[]
  onRefresh: () => Promise<void>
}

const TEST_FAILURE_TEXT: Record<string, string> = {
  timeout: '请求超时，请确认服务可达或稍后重试。',
  connection_error: '无法连接到服务，请检查网络、域名和端口。',
  tls_error: 'TLS 握手失败，请检查 HTTPS 证书和接口地址。',
  upstream_http_error: '服务返回 HTTP 错误，请确认接口格式、请求头与密钥。',
  request_failed: '请求失败，请确认接口地址、格式、请求头与密钥。',
  unauthorized: 'API Key 被拒绝，请编辑服务并替换密钥。',
  invalid_embedding_response: '向量响应不可用，请确认模型能力与维度。',
  invalid_chat_response: '没有返回可用文本，请确认模型支持当前接口格式。',
  models_endpoint_not_found: '该服务没有可用的模型列表接口。',
  empty_model_list: '该服务返回的模型列表为空。',
  invalid_model_list_response: '该服务返回的模型列表无法识别。',
  redirect_not_allowed: '服务返回重定向，安全网关不会跟随。',
  response_too_large: '响应超过安全上限。',
  provider_validation_failed: '接口地址格式无效或域名无法解析，请检查地址和端口。',
  api_key_required_for_changed_endpoint: '接口地址变化后需要重新填写 API Key。',
  api_key_unreadable: '已保存密钥无法解密，请编辑服务并替换密钥。',
}

function testMessage(details: ModelProviderTestFailureDetails | null) {
  if (!details) return '连接测试失败，请检查服务配置。'
  return TEST_FAILURE_TEXT[details.failure_reason || ''] || '连接测试失败，请检查服务配置。'
}

function asTestDetails(value: unknown): ModelProviderTestFailureDetails | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const details = value as ModelProviderTestFailureDetails
  return typeof details.failure_reason === 'string' || typeof details.probe_kind === 'string' ? details : null
}

export function ProviderTab({
  providers,
  boundProviderIds,
  protectedProviderIds,
  bindings,
  onRefresh,
}: ProviderTabProps) {
  const [setupProvider, setSetupProvider] = useState<ModelProviderDto | 'new' | null>(null)
  const [confirmAction, setConfirmAction] = useState<{
    kind: 'disable' | 'delete'
    provider: ModelProviderDto
  } | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  const latestByProvider = useMemo(() => {
    // 服务商卡片要说明它的配置被哪些用途使用；每个用途只展示最新的配置版本。
    const result = new Map<string, Map<string, ModelBindingDto>>()
    for (const binding of bindings) {
      if (!PURPOSE_ORDER.includes(binding.purpose as (typeof PURPOSE_ORDER)[number])) continue
      const byPurpose = result.get(binding.provider_id) || new Map<string, ModelBindingDto>()
      const latest = byPurpose.get(binding.purpose)
      if (!latest || latest.config_version < binding.config_version) {
        byPurpose.set(binding.purpose, binding)
      }
      result.set(binding.provider_id, byPurpose)
    }
    return result
  }, [bindings])

  const run = async (provider: ModelProviderDto, action: () => Promise<unknown>, success: string) => {
    setBusyId(provider.id)
    setError(null)
    setMessage(null)
    try {
      await action()
      setMessage(success)
      await onRefresh()
      return true
    } catch (cause) {
      const view = toErrorView(cause)
      if (view.conflict) {
        await onRefresh().catch(() => undefined)
        setError('配置已被其他管理员更新，列表已刷新，请重新操作。')
      } else {
        setError(asTestDetails(view.details) ? testMessage(asTestDetails(view.details)) : view.message)
      }
      return false
    } finally {
      setBusyId(null)
    }
  }

  const test = async (provider: ModelProviderDto) => {
    setBusyId(provider.id)
    setError(null)
    setMessage(null)
    try {
      const result = await testModelProvider(provider.id, provider.version)
      setMessage(`连接成功 · ${result.probe_kind}${result.model_name ? ` · ${result.model_name}` : ''} · ${Math.round(result.latency_ms)} ms`)
      await onRefresh()
    } catch (cause) {
      const view = toErrorView(cause)
      setError(asTestDetails(view.details) ? testMessage(asTestDetails(view.details)) : view.message)
    } finally {
      setBusyId(null)
    }
  }

  const confirm = async () => {
    if (!confirmAction) return
    const { kind, provider } = confirmAction
    const succeeded = await run(
      provider,
      () => kind === 'disable'
        ? disableModelProvider(provider.id, provider.version)
        : deleteModelProvider(provider.id, provider.version),
      kind === 'disable' ? '服务已停用。' : '服务已删除。',
    )
    if (succeeded) setConfirmAction(null)
  }

  return (
    <section aria-label="服务商连接" className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">服务商连接</h2>
          <p className="mt-1 text-sm text-slate-600">仅支持自定义端点；密钥和请求头值加密保存且不会回显。</p>
        </div>
        <button type="button" onClick={() => setSetupProvider('new')} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white">添加 AI 服务</button>
      </div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {message ? <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p> : null}
      {!providers.length ? <div className="rounded-lg border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">还没有 AI 服务</div> : null}
      <div className="space-y-3">
        {providers.map((provider) => {
          const view = toProviderView(provider)
          const protectedBinding = protectedProviderIds.has(provider.id)
          const bound = boundProviderIds.has(provider.id)
          const disableDisabled = busyId === provider.id || !provider.enabled || protectedBinding
          const deleteDisabled = busyId === provider.id || provider.enabled || bound
          return (
            <article key={provider.id} className="rounded-xl border border-slate-200 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <h3 className="font-semibold text-slate-950">{view.name}</h3>
                  <p className="mt-1 break-all text-sm text-slate-600">{provider.api_url}</p>
                  <p className="mt-1 text-sm text-slate-600">{view.keyLabel} · {provider.api_style} · 已配置 {provider.models.length} 个模型</p>
                </div>
                <div className="text-right text-xs text-slate-500"><p>{view.enabledLabel}</p><p className="mt-1">{view.connectionStatus.label}</p></div>
              </div>
              <dl className="mt-3 grid gap-1 text-xs text-slate-600">
                {PURPOSE_ORDER.map((purpose) => {
                  const latest = latestByProvider.get(provider.id)?.get(purpose)
                  return (
                    <div key={purpose} className="flex gap-1">
                      <dt className="text-slate-500">{toPurposeLabel(purpose)}：</dt>
                      <dd>{latest ? `${latest.model_name} · v${latest.config_version}` : '未绑定'}</dd>
                    </div>
                  )
                })}
              </dl>
              {bound ? <p className="mt-3 rounded-lg bg-amber-50 p-2 text-xs text-amber-800">{protectedBinding ? '正在进行的配置仍使用此服务，不能停用或删除。' : '此服务仍有历史用途配置，删除前需先清理绑定。'}</p> : null}
              <div className="mt-4 flex flex-wrap gap-2">
                <button type="button" disabled={busyId === provider.id} onClick={() => void test(provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{busyId === provider.id ? '测试中' : '测试连接'}</button>
                <button type="button" disabled={busyId === provider.id} onClick={() => setSetupProvider(provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">编辑</button>
                <span title={disableDisabled ? (protectedBinding ? '正在被运行中配置使用。' : '服务已停用。') : undefined}><button type="button" disabled={disableDisabled} onClick={() => setConfirmAction({ kind: 'disable', provider })} className="rounded-lg border border-amber-200 px-3 py-2 text-sm text-amber-800 disabled:opacity-40">停用</button></span>
                <span title={deleteDisabled ? (provider.enabled ? '删除前请先停用。' : '仍有用途绑定。') : undefined}><button type="button" disabled={deleteDisabled} onClick={() => setConfirmAction({ kind: 'delete', provider })} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700 disabled:opacity-40">删除</button></span>
              </div>
            </article>
          )
        })}
      </div>

      {setupProvider ? (
        <ProviderSetupDialog
          provider={setupProvider === 'new' ? null : setupProvider}
          onClose={() => setSetupProvider(null)}
          onSaved={onRefresh}
        />
      ) : null}
      <ConfirmDialog
        open={confirmAction !== null}
        title={confirmAction?.kind === 'disable' ? '确认停用服务？' : '确认删除服务？'}
        description={confirmAction?.kind === 'disable' ? '停用后不能用于新的模型请求。' : '服务和加密凭据将删除，审计记录仍会保留。'}
        confirmLabel={confirmAction?.kind === 'disable' ? '确认停用' : '确认删除'}
        busy={Boolean(confirmAction && busyId === confirmAction.provider.id)}
        danger={confirmAction?.kind === 'delete'}
        onCancel={() => setConfirmAction(null)}
        onConfirm={confirm}
      />
    </section>
  )
}
