'use client'

import { useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { createModelProvider, deleteModelProvider, disableModelProvider, probeModelProviderDraft, testModelProvider, type ModelProviderDto, type ModelProviderProbeDto, updateModelProvider } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toProviderView } from '@/lib/view-models/settings'
import { ProviderSetupForm, type ProviderFormPayload } from './ProviderSetupForm'


interface ProviderTabProps {
  providers: ModelProviderDto[]
  boundProviderIds: Set<string>
  protectedProviderIds: Set<string>
  onRefresh: () => Promise<void>
}

type FormMode = 'add' | 'edit' | 'replace' | null

export function ProviderTab({ providers, boundProviderIds, protectedProviderIds, onRefresh }: ProviderTabProps) {
  const [mode, setMode] = useState<FormMode>(null)
  const [formProvider, setFormProvider] = useState<ModelProviderDto | null>(null)
  const [confirmAction, setConfirmAction] = useState<{ kind: 'replace' | 'disable' | 'delete'; provider: ModelProviderDto } | null>(null)
  const [pendingReplaceKey, setPendingReplaceKey] = useState('')
  const [probe, setProbe] = useState<ModelProviderProbeDto | null>(null)
  const [probing, setProbing] = useState(false)
  // 探测是异步的，而输入框、取消和重新打开在探测期间都可用。只清 probe 不够：
  // 在途请求返回后仍会写 success/error/loading。递增序号后，迟到的那一轮
  // 三条收尾路径全部作废，只有当前序号的结果能落到界面上。
  const probeSequence = useRef(0)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  const run = async (providerId: string, action: () => Promise<unknown>, success: string) => {
    setBusyId(providerId)
    setError(null)
    setMessage(null)
    try {
      await action()
    } catch (actionError) {
      const view = toErrorView(actionError)
      if (view.conflict) {
        await onRefresh().catch(() => undefined)
        setError('配置已被其他管理员更新，已刷新列表并保留当前输入，请确认后重试。')
      } else setError(view.message)
      setBusyId(null)
      return false
    }
    setMessage(success)
    try {
      await onRefresh()
    } catch {
      setError('操作已完成，但服务商列表刷新失败，请刷新页面确认最新状态。')
    } finally {
      setBusyId(null)
    }
    return true
  }

  // 作废在途探测并清掉已显示的结论。表单改动、取消、重新打开都要调用：
  // 返回新序号只是为了让 probeDraft 记住自己那一轮的编号。
  const invalidateProbe = () => {
    probeSequence.current += 1
    setProbe(null)
    setProbing(false)
    return probeSequence.current
  }

  const openForm = (next: FormMode, provider: ModelProviderDto | null = null) => {
    setMode(next)
    setFormProvider(provider)
    invalidateProbe()
    setError(null)
    setMessage(null)
  }

  const closeForm = () => {
    setMode(null)
    setFormProvider(null)
    invalidateProbe()
  }

  const add = async (payload: ProviderFormPayload) => {
    const succeeded = await run('new', () => createModelProvider({
      name: payload.name,
      provider_type: payload.providerType,
      api_url: payload.apiUrl,
      api_key: payload.apiKey,
      model_name: payload.modelName || undefined,
      enabled: true,
    }), '服务商已添加。')
    if (succeeded) closeForm()
  }

  const saveEdit = async (provider: ModelProviderDto, payload: ProviderFormPayload) => {
    const succeeded = await run(provider.id, () => updateModelProvider(provider.id, {
      version: provider.version,
      name: payload.name,
      api_url: payload.apiUrl,
    }), '服务商信息已更新。')
    if (succeeded) closeForm()
  }

  // 连接测试按所选服务推导出的地址与模型发起，与保存用的是同一份载荷。
  const probeDraft = async (payload: ProviderFormPayload) => {
    const sequence = invalidateProbe()
    setProbing(true)
    setError(null)
    setMessage(null)
    try {
      const result = await probeModelProviderDraft({
        api_url: payload.apiUrl,
        api_key: payload.apiKey,
        model_name: payload.modelName,
      })
      if (probeSequence.current !== sequence) return
      setProbe(result)
    } catch (probeError) {
      if (probeSequence.current !== sequence) return
      setError(toErrorView(probeError).message)
    } finally {
      if (probeSequence.current === sequence) setProbing(false)
    }
  }

  const confirm = async () => {
    if (!confirmAction) return
    const provider = confirmAction.provider
    if (confirmAction.kind === 'replace') {
      const succeeded = await run(provider.id, () => updateModelProvider(provider.id, { version: provider.version, api_key: pendingReplaceKey, replace_api_key: true, confirm_replace_api_key: true }), '密钥已替换并通过连接测试。')
      if (succeeded) {
        setPendingReplaceKey('')
        closeForm()
      }
    } else if (confirmAction.kind === 'disable') {
      await run(provider.id, () => disableModelProvider(provider.id, provider.version), '服务商已停用。')
    } else {
      await run(provider.id, () => deleteModelProvider(provider.id, provider.version), '服务商配置已删除。')
    }
    setConfirmAction(null)
  }

  return (
    <section aria-label="服务商连接" className="space-y-4">
      <div className="flex items-center justify-between gap-3"><div><h2 className="text-lg font-semibold">服务商连接</h2><p className="mt-1 text-sm text-slate-600">选择服务后只需粘贴密钥；密钥保存后只显示掩码，连接测试由后端发起。</p></div><button type="button" onClick={() => openForm('add')} className="shrink-0 whitespace-nowrap rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white">添加服务商</button></div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {message ? <p className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p> : null}
      {mode === 'add' ? <ProviderSetupForm title="添加服务商" busy={busyId === 'new'} probing={probing} probeStatus={probe ? probeStatusView(probe) : null} onProbe={(payload) => void probeDraft(payload)} onCancel={closeForm} onSave={(payload) => void add(payload)} /> : null}
      {!providers.length ? <div className="rounded-lg border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">还没有服务商</div> : null}
      <div className="space-y-3">
        {providers.map((provider) => {
          const view = toProviderView(provider)
          const bound = boundProviderIds.has(provider.id)
          const protectedBinding = protectedProviderIds.has(provider.id)
          const disableDisabled = busyId === provider.id || !provider.enabled || protectedBinding
          const deleteDisabled = busyId === provider.id || provider.enabled || bound
          const disableHint = !provider.enabled
            ? '服务商已经停用。'
            : protectedBinding
              ? '当前仍被进行中的模型配置使用，请先切换或删除相关配置。'
              : ''
          const deleteHint = provider.enabled && bound
            ? protectedBinding
              ? '当前服务商仍被进行中的模型配置使用，请先切换或删除相关配置，再停用服务商。'
              : '请先停用服务商，并删除其模型配置记录。'
            : provider.enabled
              ? '删除前请先停用服务商。'
              : bound
                ? '该服务商仍有模型配置记录（包括已停用历史配置），请先删除这些配置。'
                : ''
          if (mode === 'edit' && formProvider?.id === provider.id) return <ProviderSetupForm key={provider.id} title={`编辑 ${provider.name}`} busy={busyId === provider.id} provider={provider} onCancel={closeForm} onSave={(payload) => void saveEdit(provider, payload)} />
          if (mode === 'replace' && formProvider?.id === provider.id) return <ProviderSetupForm key={provider.id} title={`替换 ${provider.name} 的密钥`} busy={busyId === provider.id} provider={provider} keyOnly onCancel={closeForm} onSave={(payload) => { setPendingReplaceKey(payload.apiKey); setConfirmAction({ kind: 'replace', provider }) }} />
          return (
            <article key={provider.id} className="rounded-xl border border-slate-200 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3"><div><h3 className="font-semibold text-slate-950">{view.name}</h3><p className="mt-1 text-sm text-slate-600">{provider.api_url}</p><p className="mt-1 text-sm text-slate-600">{view.keyLabel}</p></div><div className="text-right text-xs text-slate-500"><p>{view.enabledLabel}</p><p className="mt-1">{view.connectionStatus.label}</p></div></div>
              {bound ? <p className="mt-3 rounded-lg bg-amber-50 p-2 text-xs text-amber-800">{protectedBinding ? '当前被进行中的模型配置使用，不能停用或删除。请先切换或删除相关配置。' : '当前仍有模型配置记录，删除前请先删除相关配置。'}</p> : null}
              <div className="mt-4 flex flex-wrap gap-2">
                <button type="button" disabled={busyId === provider.id} onClick={() => void run(provider.id, () => testModelProvider(provider.id, provider.version), '连接测试成功。')} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{busyId === provider.id ? '测试中' : '测试连接'}</button>
                <button type="button" onClick={() => openForm('edit', provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">编辑</button>
                <button type="button" onClick={() => openForm('replace', provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">替换密钥</button>
                <span className="inline-flex" title={disableDisabled ? disableHint : undefined}><button type="button" disabled={disableDisabled} onClick={() => setConfirmAction({ kind: 'disable', provider })} className="rounded-lg border border-amber-200 px-3 py-2 text-sm text-amber-800 disabled:cursor-not-allowed disabled:opacity-40">停用</button></span>
                <span className="inline-flex" title={deleteDisabled ? deleteHint : undefined}><button type="button" disabled={deleteDisabled} onClick={() => setConfirmAction({ kind: 'delete', provider })} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700 disabled:cursor-not-allowed disabled:opacity-40">删除</button></span>
              </div>
            </article>
          )
        })}
      </div>
      <ConfirmDialog open={confirmAction !== null} title={confirmAction?.kind === 'replace' ? '确认替换 API Key？' : confirmAction?.kind === 'disable' ? '确认停用服务商？' : '确认删除服务商？'} description={confirmAction?.kind === 'replace' ? '旧密钥不会回显；后端会先测试新密钥，失败时保留旧配置。' : confirmAction?.kind === 'disable' ? '停用后不能用于新的模型请求。' : '配置删除后不可恢复，但审计记录会保留。'} confirmLabel={confirmAction?.kind === 'replace' ? '替换并测试' : confirmAction?.kind === 'disable' ? '确认停用' : '确认删除'} busy={confirmAction ? busyId === confirmAction.provider.id : false} danger={confirmAction?.kind === 'delete'} onCancel={() => setConfirmAction(null)} onConfirm={confirm} />
    </section>
  )
}

function probeStatusView(probe: ModelProviderProbeDto): { text: string; tone: string } {
  if (probe.status === 'success') {
    return {
      text: `连接成功 · 延迟 ${Math.round(probe.latency_ms)} ms · 上游返回 ${probe.response_model ?? '未知模型'} · 维度 ${probe.response_dimension ?? '未知'}`,
      tone: 'bg-emerald-50 text-emerald-800',
    }
  }
  if (probe.response_dimension !== null && probe.response_dimension !== probe.expected_dimension) {
    return {
      text: `维度不匹配：期望 ${probe.expected_dimension}，实际 ${probe.response_dimension}。该模型产出的向量无法写入题库。`,
      tone: 'bg-red-50 text-red-700',
    }
  }
  return { text: `连接失败（${probe.failure_reason ?? '未知原因'}）`, tone: 'bg-red-50 text-red-700' }
}
