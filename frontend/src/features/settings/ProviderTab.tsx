// 模块职责：前端业务功能模块（frontend/src/features/settings/ProviderTab.tsx）。
/**
 * 模块职责：服务商列表页签，提供服务商的测试、停用、删除与配置入口。
 */

'use client'

import { useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  deleteModelProvider,
  disableModelProvider,
  enableModelProvider,
  testModelProvider,
  type ModelProviderDto,
} from '@/lib/api'
import { connectionFailureText, toErrorView } from '@/lib/view-models/errors'
import { toProviderView } from '@/lib/view-models/settings'

import { assignmentSpec, assignmentTitle } from './assignmentSettings'
import { ProviderSetupDialog, type ProviderActiveBindingRef } from './ProviderSetupDialog'

/** 服务商被各用途绑定的摘要，用于明确展示停用/删除阻塞原因与快捷跳转。 */
export interface ProviderBindingUsage {
  protectedPurposes: string[]
  historicalPurposes: string[]
  primaryPurposes?: string[]
  fallbackPurposes?: string[]
  activeFallbackPurposes?: string[]
  allPurposes: string[]
  activeBindings?: ProviderActiveBindingRef[]
}

interface ProviderTabProps {
  providers: ModelProviderDto[]
  boundProviderIds: Set<string>
  protectedProviderIds: Set<string>
  providerBindings?: Map<string, ProviderBindingUsage>
  onSelectTab?: (purpose: string) => void
  stale?: boolean
  onRefresh: () => Promise<void>
}

// 冲突说明统一一处文案：列表已刷新，管理员需要重新操作。
const CONFLICT_REFRESH_TEXT = '配置已被其他管理员更新，列表已刷新，请重新操作。'

/** 渲染服务商列表与操作；支持停用/重新启用，并明示受绑定阻塞的用途。 */
export function ProviderTab({
  providers,
  boundProviderIds,
  protectedProviderIds,
  providerBindings,
  onSelectTab,
  stale: pageStale,
  onRefresh,
}: ProviderTabProps) {
  const [setupProvider, setSetupProvider] = useState<ModelProviderDto | 'new' | null>(null)
  const [confirmAction, setConfirmAction] = useState<{
    kind: 'disable' | 'enable' | 'delete'
    provider: ModelProviderDto
  } | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const listStale = pageStale ?? stale
  const blocked = listStale || busyId !== null
  const [testModels, setTestModels] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  // 快速连点会在 busyId 生效前再次触发；这里用 ref 挡住同一服务商的并发操作。
  const runningRef = useRef(new Set<string>())

  const beginRun = (providerId: string) => {
    if (blocked || runningRef.current.size > 0) return false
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

  const refreshOrThrow = async () => {
    try {
      await onRefresh()
      setStale(false)
      setNotice(null)
    } catch (cause) {
      setStale(true)
      setNotice('操作结果已返回，但配置列表刷新失败，请重新读取后再操作。')
      throw cause
    }
  }

  const refreshList = async () => {
    try { await refreshOrThrow() } catch { /* 失败提示和锁定由 refreshOrThrow 处理。 */ }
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
    const selected = testModels[provider.id]
    const validSelected = selected && provider.models.some((item) => item.id === selected) ? selected : undefined
    try {
      const result = await testModelProvider(provider.id, provider.version, validSelected)
      if (result.status !== 'success') {
        setError(connectionFailureText(result.failure_reason) || '模型连接测试失败，请检查服务地址和配置。')
        return
      }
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
    await run(
      provider,
      () => kind === 'disable'
        ? disableModelProvider(provider.id, provider.version)
        : kind === 'enable'
          ? enableModelProvider(provider.id, provider.version)
          : deleteModelProvider(provider.id, provider.version),
      kind === 'disable' ? '服务已停用。' : kind === 'enable' ? '服务已启用。' : '服务已删除。',
    )
    setConfirmAction(null)
  }

  const disabledFallbackPurposes = confirmAction?.kind === 'disable'
    ? providerBindings?.get(confirmAction.provider.id)?.activeFallbackPurposes ?? []
    : []

  return (
    <section aria-label="服务商连接" className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">服务商连接</h2>
          <p className="mt-1 text-sm text-slate-600">可从服务商预设开始，也可填写自定义端点。密钥和请求头值加密保存。</p>
        </div>
        <button type="button" disabled={blocked} onClick={() => setSetupProvider('new')} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white">添加 AI 服务</button>
      </div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {message ? <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p> : null}
      {listStale ? <div className="flex flex-wrap items-center gap-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-800">
        {notice && <p role="status">{notice}</p>}
        {pageStale === undefined && <button type="button" disabled={busyId !== null} onClick={() => void refreshList()} className="rounded-lg border border-amber-300 bg-white px-2 py-1">重新读取</button>}
      </div> : null}
      {!providers.length ? <div className="rounded-lg border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">还没有 AI 服务</div> : null}
      <div className="space-y-3">
        {providers.map((provider) => {
          const view = toProviderView(provider)
          const busy = busyId === provider.id
          const protectedBinding = protectedProviderIds.has(provider.id)
          const bound = boundProviderIds.has(provider.id)
          const usage = providerBindings?.get(provider.id)
          const disableDisabled = blocked || !provider.enabled || protectedBinding
          const deleteDisabled = blocked || provider.enabled || bound
          const disableTitle = busy
            ? '正在执行操作，请稍候。'
            : protectedBinding
              ? '正在被运行中配置使用。'
              : undefined
          const deleteTitle = busy
            ? '正在执行操作，请稍候。'
            : provider.enabled
              ? '删除前请先停用。'
              : bound
                ? '仍有模型角色引用，请先解除引用。'
                : undefined
          const connectionToneClass = view.connectionStatus.tone === 'success'
            ? 'text-emerald-700'
            : view.connectionStatus.tone === 'danger'
              ? 'text-rose-600'
              : 'text-slate-500'
          const blockerPurposes = provider.enabled
            ? (usage?.protectedPurposes ?? [])
            : (usage?.allPurposes ?? [])
          const showBlockerNotice = blockerPurposes.length > 0
            && ((provider.enabled && protectedBinding) || (!provider.enabled && bound))
          return (
            <article key={provider.id} className="rounded-xl border border-slate-200 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <h3 className="font-semibold text-slate-950">{view.name}</h3>
                  <p className="mt-1 break-all text-sm text-slate-600">{provider.api_url}</p>
                  <p className="mt-1 text-sm text-slate-600">{view.keyLabel} · {provider.api_style} · 已配置 {provider.models.length} 个模型</p>
                </div>
                <div className="text-right text-xs">
                  <p className={provider.enabled ? 'font-medium text-emerald-700' : 'text-slate-500'}>{view.enabledLabel}</p>
                  <p className={`mt-1 ${connectionToneClass}`}>{view.connectionStatus.label}</p>
                </div>
              </div>
              {showBlockerNotice ? (
                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-amber-50/70 px-3 py-2 text-xs text-amber-900">
                  <span>
                    {provider.enabled
                      ? `以下角色的配置仍依赖此服务商：${blockerPurposes.map(assignmentTitle).join('、')}`
                      : (() => {
                        const hasPrimary = (usage?.primaryPurposes?.length ?? 0) > 0
                        const hasFallback = (usage?.fallbackPurposes?.length ?? 0) > 0
                        const hasActiveRef = (usage?.protectedPurposes.length ?? 0) > 0
                          || (usage?.activeFallbackPurposes?.length ?? 0) > 0
                        const prefix = hasFallback && !hasPrimary
                          ? '删除前需先清理备用模型引用：'
                          : hasFallback && hasPrimary
                            ? '删除前需先清理绑定与备用模型引用：'
                            : '删除前需先清理绑定：'
                        return `${prefix}${blockerPurposes.map(assignmentTitle).join('、')}${!hasActiveRef ? '（均为未生效配置）' : ''}`
                      })()}
                  </span>
                  {onSelectTab && blockerPurposes.some(assignmentSpec) ? (
                    <div className="flex flex-wrap gap-1.5">
                      {blockerPurposes.filter(assignmentSpec).map((purpose) => (
                        <button
                          key={purpose}
                          type="button"
                          onClick={() => onSelectTab(purpose)}
                          className="rounded-md border border-amber-300 bg-white px-2 py-0.5 font-medium text-amber-900 hover:bg-amber-50"
                        >
                          前往{assignmentTitle(purpose)}
                        </button>
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}
              <div className="mt-4 flex flex-wrap items-center gap-2">
                {provider.models.length > 1 ? (
                  <select
                    aria-label={`${view.name}测试模型`}
                    disabled={blocked}
                    value={provider.models.some((item) => item.id === testModels[provider.id]) ? (testModels[provider.id] ?? '') : ''}
                    onChange={(event) => setTestModels((current) => ({ ...current, [provider.id]: event.target.value }))}
                    className="max-w-52 rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-sm text-slate-700 disabled:opacity-50"
                  >
                    <option value="">默认测试模型</option>
                    {provider.models.map((item) => (
                      <option key={item.id} value={item.id}>{item.alias || item.display_name || item.id}</option>
                    ))}
                  </select>
                ) : null}
                <button type="button" disabled={blocked} onClick={() => void test(provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{busy ? '测试中' : '测试连接'}</button>
                <button type="button" disabled={blocked} onClick={() => setSetupProvider(provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">编辑</button>
                {provider.enabled ? (
                  <span title={disableTitle}><button type="button" disabled={disableDisabled} onClick={() => setConfirmAction({ kind: 'disable', provider })} className="rounded-lg border border-amber-200 px-3 py-2 text-sm text-amber-800 disabled:opacity-40">停用</button></span>
                ) : (
                  <span title={busy ? '正在执行操作，请稍候。' : undefined}><button type="button" disabled={blocked} onClick={() => setConfirmAction({ kind: 'enable', provider })} className="rounded-lg border border-emerald-200 px-3 py-2 text-sm text-emerald-800 hover:bg-emerald-50 disabled:opacity-40">启用</button></span>
                )}
                <span title={deleteTitle}><button type="button" disabled={deleteDisabled} onClick={() => setConfirmAction({ kind: 'delete', provider })} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700 disabled:opacity-40">删除</button></span>
              </div>
            </article>
          )
        })}
      </div>

      {setupProvider ? (
        <ProviderSetupDialog
          provider={setupProvider === 'new' ? null : setupProvider}
          activeBindings={setupProvider === 'new' ? [] : (providerBindings?.get(setupProvider.id)?.activeBindings ?? [])}
          onClose={() => setSetupProvider(null)}
          stale={listStale}
          onSaved={refreshOrThrow}
        />
      ) : null}
      <ConfirmDialog
        open={confirmAction !== null}
        title={
          confirmAction?.kind === 'disable'
            ? '确认停用服务？'
            : confirmAction?.kind === 'enable'
              ? '确认启用服务？'
              : '确认删除服务？'
        }
        description={
          confirmAction?.kind === 'disable'
            ? (disabledFallbackPurposes.length
              ? `停用后，以下角色将失去此备用模型的自动降级能力：${disabledFallbackPurposes.map(assignmentTitle).join('、')}。主模型仍可使用。`
              : '停用后不能用于新的模型请求。')
            : confirmAction?.kind === 'enable'
              ? '启用后，已分配此服务的角色可以继续使用它。'
              : '将删除此服务商及其加密凭据。'
        }
        confirmLabel={
          confirmAction?.kind === 'disable'
            ? '确认停用'
            : confirmAction?.kind === 'enable'
              ? '确认启用'
              : '确认删除'
        }
        busy={Boolean(confirmAction && busyId === confirmAction.provider.id)}
        danger={confirmAction?.kind === 'delete'}
        onCancel={() => setConfirmAction(null)}
        onConfirm={confirm}
      />
    </section>
  )
}
