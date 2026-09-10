'use client'

import { useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  createModelProvider,
  deleteModelProvider,
  disableModelProvider,
  getModelProviderPresets,
  testModelProvider,
  type ModelProviderDto,
  type ModelProviderPresetDto,
  updateModelProvider,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toProviderView } from '@/lib/view-models/settings'
import { ModelDiscoveryDialog } from './ModelDiscoveryDialog'


interface ProviderTabProps {
  providers: ModelProviderDto[]
  boundProviderIds: Set<string>
  onRefresh: () => Promise<void>
}

interface ProviderFormState {
  name: string
  providerType: string
  apiUrl: string
  targetId: string | null
  apiKey: string
  authMode: 'bearer' | 'none'
  presetId: string
}

const emptyForm = (): ProviderFormState => ({
  name: '',
  providerType: 'siliconflow',
  apiUrl: 'https://api.siliconflow.cn/v1',
  targetId: null,
  apiKey: '',
  authMode: 'bearer',
  presetId: '',
})

export function ProviderTab({ providers, boundProviderIds, onRefresh }: ProviderTabProps) {
  const [adding, setAdding] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [replacingId, setReplacingId] = useState<string | null>(null)
  const [confirmAction, setConfirmAction] = useState<{
    kind: 'replace' | 'disable' | 'delete'
    provider: ModelProviderDto
  } | null>(null)
  const [form, setForm] = useState<ProviderFormState>(emptyForm)
  const [presets, setPresets] = useState<ModelProviderPresetDto[]>([])
  const [presetError, setPresetError] = useState<string | null>(null)
  const [loadingPresets, setLoadingPresets] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [discoveryProvider, setDiscoveryProvider] = useState<ModelProviderDto | null>(null)

  const openAddForm = () => {
    setAdding(true)
    setForm(emptyForm())
    setLoadingPresets(true)
    setPresetError(null)
    void getModelProviderPresets()
      .then(setPresets)
      .catch(() => setPresetError('无法加载模板，仍可手动填写公网 API 地址。'))
      .finally(() => setLoadingPresets(false))
  }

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
      } else {
        setError(view.message)
      }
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

  const selectPreset = (presetId: string) => {
    const preset = presets.find((candidate) => candidate.id === presetId)
    if (!preset) {
      setForm((current) => ({
        ...current,
        presetId: '',
        targetId: null,
        apiUrl: current.apiUrl || emptyForm().apiUrl,
        authMode: 'bearer',
      }))
      return
    }
    setForm((current) => ({
      ...current,
      presetId,
      name: preset.display_name,
      providerType: preset.provider_type,
      apiUrl: preset.api_url || '',
      targetId: preset.target_id || null,
      apiKey: preset.auth_mode === 'none' ? '' : current.apiKey,
      authMode: preset.auth_mode,
    }))
  }

  const add = async () => {
    const name = form.name.trim()
    const apiUrl = form.apiUrl.trim()
    if (!name || (!form.targetId && !apiUrl) || (form.authMode === 'bearer' && !form.apiKey.trim())) {
      setError('名称、连接目标以及需要认证时的 API Key 均为必填项。')
      return
    }
    const payload = {
      name,
      provider_type: form.providerType,
      api_key: form.authMode === 'none' ? '' : form.apiKey,
      enabled: true,
      ...(form.targetId ? { target_id: form.targetId } : { api_url: apiUrl }),
    }
    const succeeded = await run(
      'new',
      () => createModelProvider(payload),
      '服务商已添加。请执行连接测试确认可用性。',
    )
    if (succeeded) {
      setAdding(false)
      setForm(emptyForm())
    }
  }

  const saveEdit = async (provider: ModelProviderDto) => {
    const name = form.name.trim()
    const apiUrl = form.apiUrl.trim()
    if (!name || (!form.targetId && !apiUrl)) {
      setError('名称和连接目标均为必填项。')
      return
    }
    const succeeded = await run(
      provider.id,
      () => updateModelProvider(provider.id, {
        version: provider.version,
        name,
        ...(form.targetId ? {} : { api_url: apiUrl }),
      }),
      '服务商信息已更新。',
    )
    if (succeeded) setEditingId(null)
  }

  const confirm = async () => {
    if (!confirmAction) return
    const provider = confirmAction.provider
    if (confirmAction.kind === 'replace') {
      const succeeded = await run(
        provider.id,
        () => updateModelProvider(provider.id, {
          version: provider.version,
          api_key: form.apiKey,
          replace_api_key: true,
          confirm_replace_api_key: true,
        }),
        '密钥已替换并通过连接测试。',
      )
      if (succeeded) {
        setReplacingId(null)
        setForm(emptyForm())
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
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">服务商连接</h2>
          <p className="mt-1 text-sm text-slate-600">密钥保存后只显示掩码，连接测试由后端发起。</p>
        </div>
        <button
          type="button"
          onClick={openAddForm}
          className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white"
        >
          添加服务商
        </button>
      </div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {message ? <p className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p> : null}
      {adding ? (
        <ProviderForm
          title="添加服务商"
          form={form}
          busy={busyId === 'new'}
          includeKey
          presets={presets}
          loadingPresets={loadingPresets}
          presetError={presetError}
          onPresetChange={selectPreset}
          onChange={setForm}
          onCancel={() => setAdding(false)}
          onSave={() => void add()}
        />
      ) : null}
      {!providers.length ? <div className="rounded-lg border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">还没有服务商</div> : null}
      <div className="space-y-3">
        {providers.map((provider) => {
          const view = toProviderView(provider)
          const bound = boundProviderIds.has(provider.id)
          if (editingId === provider.id) {
            return (
              <ProviderForm
                key={provider.id}
                title={`编辑 ${provider.name}`}
                form={form}
                busy={busyId === provider.id}
                onChange={setForm}
                onCancel={() => setEditingId(null)}
                onSave={() => void saveEdit(provider)}
              />
            )
          }
          if (replacingId === provider.id) {
            return (
              <ProviderForm
                key={provider.id}
                title={`替换 ${provider.name} 的密钥`}
                form={form}
                busy={busyId === provider.id}
                includeKey
                keyOnly
                onChange={setForm}
                onCancel={() => setReplacingId(null)}
                onSave={() => {
                  if (form.apiKey.length < 8) {
                    setError('API Key 至少需要 8 个字符。')
                  } else {
                    setConfirmAction({ kind: 'replace', provider })
                  }
                }}
              />
            )
          }
          const connectionReference = provider.target_id
            ? `部署目标：${provider.target_id}`
            : provider.api_url || '未提供连接地址'
          const canReplaceKey = provider.target_id === null || provider.has_api_key
          return (
            <article key={provider.id} className="rounded-xl border border-slate-200 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h3 className="font-semibold text-slate-950">{view.name}</h3>
                  <p className="mt-1 text-sm text-slate-600">{connectionReference}</p>
                  <p className="mt-1 text-sm text-slate-600">{view.keyLabel}</p>
                </div>
                <div className="text-right text-xs text-slate-500">
                  <p>{view.enabledLabel}</p>
                  <p className="mt-1">{view.connectionStatus.label}</p>
                </div>
              </div>
              {bound ? <p className="mt-3 rounded-lg bg-amber-50 p-2 text-xs text-amber-800">当前被题目向量配置使用，不能停用或删除。</p> : null}
              <div className="mt-4 flex flex-wrap gap-2">
                <button type="button" disabled={busyId === provider.id} onClick={() => void run(provider.id, () => testModelProvider(provider.id, provider.version), '连接测试成功。')} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{busyId === provider.id ? '测试中' : '测试连接'}</button>
                <button type="button" disabled={!provider.enabled || busyId === provider.id} onClick={() => setDiscoveryProvider(provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">发现模型</button>
                <button type="button" onClick={() => { setEditingId(provider.id); setForm(providerFormForEdit(provider)) }} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">编辑</button>
                {canReplaceKey ? <button type="button" onClick={() => { setReplacingId(provider.id); setForm({ ...emptyForm(), authMode: 'bearer' }) }} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">替换密钥</button> : null}
                <button type="button" disabled={!provider.enabled || bound} onClick={() => setConfirmAction({ kind: 'disable', provider })} className="rounded-lg border border-amber-200 px-3 py-2 text-sm text-amber-800 disabled:opacity-40">停用</button>
                <button type="button" disabled={provider.enabled || bound} onClick={() => setConfirmAction({ kind: 'delete', provider })} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700 disabled:opacity-40">删除</button>
              </div>
            </article>
          )
        })}
      </div>
      <ModelDiscoveryDialog provider={discoveryProvider} onClose={() => setDiscoveryProvider(null)} />
      <ConfirmDialog
        open={confirmAction !== null}
        title={confirmAction?.kind === 'replace' ? '确认替换 API Key？' : confirmAction?.kind === 'disable' ? '确认停用服务商？' : '确认删除服务商？'}
        description={confirmAction?.kind === 'replace' ? '旧密钥不会回显；后端会先测试新密钥，失败时保留旧配置。' : confirmAction?.kind === 'disable' ? '停用后不能用于新的模型请求。' : '配置删除后不可恢复，但审计记录会保留。'}
        confirmLabel={confirmAction?.kind === 'replace' ? '替换并测试' : confirmAction?.kind === 'disable' ? '确认停用' : '确认删除'}
        busy={confirmAction ? busyId === confirmAction.provider.id : false}
        danger={confirmAction?.kind === 'delete'}
        onCancel={() => setConfirmAction(null)}
        onConfirm={confirm}
      />
    </section>
  )
}

function providerFormForEdit(provider: ModelProviderDto): ProviderFormState {
  return {
    name: provider.name,
    providerType: provider.provider_type,
    apiUrl: provider.api_url || '',
    targetId: provider.target_id || null,
    apiKey: '',
    authMode: provider.target_id && !provider.has_api_key ? 'none' : 'bearer',
    presetId: '',
  }
}

interface ProviderFormProps {
  title: string
  form: ProviderFormState
  busy: boolean
  includeKey?: boolean
  keyOnly?: boolean
  presets?: ModelProviderPresetDto[]
  loadingPresets?: boolean
  presetError?: string | null
  onPresetChange?: (presetId: string) => void
  onChange: (form: ProviderFormState) => void
  onCancel: () => void
  onSave: () => void
}

function ProviderForm({
  title,
  form,
  busy,
  includeKey = false,
  keyOnly = false,
  presets = [],
  loadingPresets = false,
  presetError = null,
  onPresetChange,
  onChange,
  onCancel,
  onSave,
}: ProviderFormProps) {
  const usesTarget = form.targetId !== null
  return (
    <section className="rounded-xl border border-slate-300 bg-slate-50 p-4">
      <h3 className="font-semibold">{title}</h3>
      <div className="mt-4 grid gap-3">
        {onPresetChange ? (
          <label className="grid gap-1 text-sm">
            服务商模板
            <select value={form.presetId} disabled={busy || loadingPresets} onChange={(event) => onPresetChange(event.target.value)} className="rounded-lg border border-slate-300 px-3 py-2">
              <option value="">手动填写公网地址</option>
              {presets.map((preset) => <option key={preset.id} value={preset.id}>{preset.display_name}</option>)}
            </select>
          </label>
        ) : null}
        {loadingPresets ? <p className="text-xs text-slate-600">正在加载服务商模板…</p> : null}
        {presetError ? <p role="alert" className="text-xs text-amber-800">{presetError}</p> : null}
        {!keyOnly ? (
          <>
            <label className="grid gap-1 text-sm">
              显示名称
              <input value={form.name} disabled={busy} onChange={(event) => onChange({ ...form, name: event.target.value })} className="rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {usesTarget ? <p className="rounded-lg bg-slate-100 p-3 text-sm text-slate-700">已选择部署目标：{form.targetId}。浏览器不会提交地址、端口或 IP。</p> : (
              <label className="grid gap-1 text-sm">
                API 地址
                <input value={form.apiUrl} disabled={busy} onChange={(event) => onChange({ ...form, apiUrl: event.target.value, presetId: '' })} className="rounded-lg border border-slate-300 px-3 py-2" />
              </label>
            )}
          </>
        ) : null}
        {includeKey && form.authMode === 'bearer' ? (
          <label className="grid gap-1 text-sm">
            API Key
            <input type="password" autoComplete="new-password" value={form.apiKey} disabled={busy} onChange={(event) => onChange({ ...form, apiKey: event.target.value })} className="rounded-lg border border-slate-300 px-3 py-2" />
          </label>
        ) : null}
      </div>
      <div className="mt-4 flex gap-2">
        <button type="button" disabled={busy} onClick={onSave} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-50">{busy ? '保存中' : '保存'}</button>
        <button type="button" disabled={busy} onClick={onCancel} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">取消</button>
      </div>
    </section>
  )
}
