// 模块职责：前端业务功能模块（frontend/src/features/settings/ProviderTab.tsx）。
/**
 * 模块职责：服务商列表页签，提供服务商的测试、停用、删除与配置入口。
 */

'use client'

import { useMemo, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  deleteModelProvider,
  disableModelProvider,
  testModelProvider,
  type ModelBindingDto,
  type ModelProviderDto,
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

// 冲突说明统一一处文案：列表已刷新，管理员需要重新操作。
const CONFLICT_REFRESH_TEXT = '配置已被其他管理员更新，列表已刷新，请重新操作。'

/** 渲染服务商列表与操作；被用途绑定或受保护的服务商禁止删除。 */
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
  const [notice, setNotice] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  // 快速连点会在 busyId 生效前再次触发；这里用 ref 挡住同一服务商的并发操作。
  const runningRef = useRef(new Set<string>())

  const beginRun = (providerId: string) => {
    if (runningRef.current.has(providerId)) return false
    runningRef.current.add(providerId)
    setBusyId(providerId)
    setError(null)
    setNotice(null)
    setMessage(null)
    return true
  }

  const finishRun = (providerId: string) => {
    runningRef.current.delete(providerId)
    setBusyId(null)
  }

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

  // 刷新失败只补一条提示，不改写操作结果：列表仍是旧版本，界面不能假装没发生过。
  const refreshList = async () => {
    try {
      await onRefresh()
    } catch {
      // 刷新失败不改写操作结果，只提示列表可能已过期。
      setNotice('操作结果已返回，但配置列表刷新失败，请刷新页面确认最新状态。')
    }
  }

  const run = async (provider: ModelProviderDto, action: () => Promise<unknown>, success: string) => {
    if (!beginRun(provider.id)) return false
    try {
      await action()
      setMessage(success)
      await refreshList()
      return true
    } catch (cause) {
      const view = toErrorView(cause)
      setError(view.conflict ? CONFLICT_REFRESH_TEXT : view.message)
      await refreshList()
      return false
    } finally {
      finishRun(provider.id)
    }
  }

  /** 执行测试并保留真实结果；失败原因与冲突说明都照实显示。 */
  const runTest = async (provider: ModelProviderDto) => {
    try {
      const result = await testModelProvider(provider.id, provider.version)
      setMessage(`连接成功 · ${result.probe_kind}${result.model_name ? ` · ${result.model_name}` : ''} · ${Math.round(result.latency_ms)} ms`)
    } catch (cause) {
      const view = toErrorView(cause)
      setError(view.conflict ? CONFLICT_REFRESH_TEXT : view.message)
    }
  }

  const test = async (provider: ModelProviderDto) => {
    if (!beginRun(provider.id)) return
    try {
      await runTest(provider)
      // 成功和业务失败都会推进后端版本，冲突则说明列表已过期；这些结果都必须刷新。
      // 否则列表里的版本还是旧的，下一次测试或保存会继续拿过期版本重试。
      await refreshList()
    } finally {
      finishRun(provider.id)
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
      {notice ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{notice}</p> : null}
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
