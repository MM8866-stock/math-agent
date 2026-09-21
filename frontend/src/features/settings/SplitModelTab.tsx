'use client'

import { useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  activateModelBinding,
  createQuestionSplitDraft,
  deactivateModelBinding,
  reactivateModelBinding,
  deleteModelBinding,
  testModelBinding,
  type ModelBindingDto,
  type ModelBindingPurposeDto,
  type ModelProviderDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toBindingStatusView } from '@/lib/view-models/settings'

type ConfirmAction =
  | { kind: 'activate'; binding: ModelBindingDto }
  | { kind: 'deactivate'; binding: ModelBindingDto }
  | { kind: 'reactivate'; binding: ModelBindingDto }
  | { kind: 'delete'; binding: ModelBindingDto }
  | null

interface SplitModelTabProps {
  purpose: ModelBindingPurposeDto | null
  providers: ModelProviderDto[]
  onRefresh: () => Promise<void>
}

export function SplitModelTab({ purpose, providers, onRefresh }: SplitModelTabProps) {
  const [editing, setEditing] = useState(false)
  const [providerId, setProviderId] = useState('')
  const [modelName, setModelName] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirmation, setConfirmation] = useState<ConfirmAction>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const active = purpose?.active || null
  const versions = purpose?.versions || []
  const configuredChatProviders = providers.filter(
    (provider) => provider.enabled && provider.models.some((model) => model.supports_chat),
  )
  const configuredChatModels = (
    configuredChatProviders.find((provider) => provider.id === providerId)?.models || []
  ).filter((model) => model.supports_chat)

  const refreshAfterMutation = async () => {
    try {
      await onRefresh()
      return true
    } catch {
      setNotice('操作已完成，但配置列表刷新失败，请刷新页面确认最新状态。')
      return false
    }
  }

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await action()
      await refreshAfterMutation()
      return true
    } catch (actionError) {
      const view = toErrorView(actionError)
      if (view.conflict) {
        // 页面里还留着旧的 config_version；不刷新就会一直用过期版本重试。
        // 刷新列表但保留当前输入，让管理员确认后重试。
        await onRefresh().catch(() => undefined)
        setError('配置已被其他管理员更新，已刷新配置列表并保留当前输入，请确认后重试。')
      } else {
        setError(view.message)
      }
      return false
    } finally {
      setBusy(false)
    }
  }

  // 绑定只能选择服务配置里声明支持聊天的模型，不能把临时远程列表当成配置来源。
  const selectProvider = (nextProviderId: string) => {
    if (nextProviderId === providerId) return
    const nextProvider = configuredChatProviders.find((item) => item.id === nextProviderId)
    setProviderId(nextProviderId)
    setModelName(nextProvider?.models.find((model) => model.supports_chat)?.id || '')
  }

  const closeEditor = () => {
    setEditing(false)
    setModelName('')
  }

  const createDraft = async () => {
    if (!providerId) {
      setError('请先选择服务商。')
      return
    }
    if (!modelName.trim()) {
      setError('请填写模型名。')
      return
    }
    const succeeded = await run(() =>
      createQuestionSplitDraft({ provider_id: providerId, model_name: modelName.trim() }),
    )
    if (succeeded) closeEditor()
  }

  const activate = async (binding: ModelBindingDto) => {
    const succeeded = await run(() => activateModelBinding(binding.id, binding.config_version))
    if (succeeded) setConfirmation(null)
  }

  const deactivate = async (binding: ModelBindingDto) => {
    const succeeded = await run(() => deactivateModelBinding(binding.id, binding.config_version))
    if (succeeded) setConfirmation(null)
  }

  const reactivate = async (binding: ModelBindingDto) => {
    const succeeded = await run(() => reactivateModelBinding(binding.id, binding.config_version))
    if (succeeded) setConfirmation(null)
  }

  const deleteBinding = async (binding: ModelBindingDto) => {
    const succeeded = await run(() => deleteModelBinding(binding.id, binding.config_version))
    if (succeeded) setConfirmation(null)
  }

  const confirm = async () => {
    if (!confirmation) return
    if (confirmation.kind === 'activate') await activate(confirmation.binding)
    if (confirmation.kind === 'deactivate') await deactivate(confirmation.binding)
    if (confirmation.kind === 'reactivate') await reactivate(confirmation.binding)
    if (confirmation.kind === 'delete') await deleteBinding(confirmation.binding)
  }

  const confirmationContent = getConfirmationContent(confirmation)

  return (
    <section aria-label="切题模型用途" className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">切题模型配置</h2>
          <p className="mt-1 text-sm text-slate-600">
            配置切题使用的大模型；启用后对后续导入任务立即生效，不影响已有候选题。
          </p>
        </div>
        <button
          type="button"
          disabled={busy || configuredChatProviders.length === 0}
          onClick={() => {
            const firstProvider = configuredChatProviders[0]
            setEditing(true)
            setProviderId(firstProvider?.id || '')
            setModelName(firstProvider?.models.find((model) => model.supports_chat)?.id || '')
          }}
          className="shrink-0 whitespace-nowrap rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
        >
          添加配置
        </button>
      </div>

      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {notice ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{notice}</p> : null}

      <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white">
        {versions.length > 0 ? versions.map((binding) => (
          <BindingRow
            key={binding.id}
            binding={binding}
            isCurrent={binding.id === active?.id}
            busy={busy}
            onTest={() => void run(() => testModelBinding(binding.id, binding.config_version))}
            onActivate={() => setConfirmation({ kind: 'activate', binding })}
            onDeactivate={() => setConfirmation({ kind: 'deactivate', binding })}
            onReactivate={() => setConfirmation({ kind: 'reactivate', binding })}
            onDelete={() => setConfirmation({ kind: 'delete', binding })}
          />
        )) : (
          <div className="p-8 text-center text-sm text-slate-500">尚未添加切题模型配置</div>
        )}
      </div>

      {editing ? (
        <section className="rounded-2xl border border-blue-200 bg-blue-50/40 p-4">
          <div className="flex items-center justify-between gap-3">
            <h3 className="font-semibold text-slate-950">添加切题模型配置</h3>
            <button
              type="button"
              disabled={busy}
              onClick={closeEditor}
              className="text-sm text-slate-600 hover:text-slate-950 disabled:opacity-50"
            >
              取消
            </button>
          </div>
          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            <label className="grid gap-1 text-sm font-medium text-slate-800">
              服务商
              <select
                value={providerId}
                disabled={busy}
                onChange={(event) => selectProvider(event.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 font-normal"
              >
                <option value="">请选择</option>
                {configuredChatProviders.map((item) => (
                  <option key={item.id} value={item.id}>{item.name}</option>
                ))}
              </select>
            </label>
            <label className="grid gap-1 text-sm font-medium text-slate-800">
              切题模型
              <select
                value={modelName}
                disabled={busy || !providerId}
                onChange={(event) => setModelName(event.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 font-normal"
              >
                <option value="">请选择</option>
                {configuredChatModels.map((model) => (
                  <option key={model.id} value={model.id}>{model.alias || model.display_name || model.id}</option>
                ))}
              </select>
            </label>
          </div>
          <p className="mt-3 text-xs text-slate-500">
            模型来自服务商配置中标记为“聊天”的模型；创建后需先测试通过才能启用。
          </p>
          <div className="mt-4 flex gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => void createDraft()}
              className="rounded-lg bg-slate-950 px-3 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {busy ? '保存中' : '添加'}
            </button>
          </div>
        </section>
      ) : null}

      <ConfirmDialog
        open={confirmation !== null}
        title={confirmationContent.title}
        description={confirmationContent.description}
        confirmLabel={confirmationContent.confirmLabel}
        busyLabel={confirmationContent.busyLabel}
        busy={busy}
        danger={confirmationContent.danger}
        onCancel={() => setConfirmation(null)}
        onConfirm={confirm}
      />
    </section>
  )
}

function BindingRow({
  binding,
  isCurrent,
  busy,
  onTest,
  onActivate,
  onDeactivate,
  onReactivate,
  onDelete,
}: {
  binding: ModelBindingDto
  isCurrent: boolean
  busy: boolean
  onTest: () => void
  onActivate: () => void
  onDeactivate: () => void
  onReactivate: () => void
  onDelete: () => void
}) {
  const status = toBindingStatusView(binding.status, isCurrent, binding.enabled)
  const isDeletable = ['draft', 'ready', 'failed', 'retired', 'active'].includes(binding.status)

  return (
    <article className={`flex flex-wrap items-center gap-x-4 gap-y-3 border-b border-slate-200 px-5 py-4 last:border-b-0 ${isCurrent ? 'bg-blue-50/60 ring-1 ring-inset ring-blue-500' : ''}`}>
      <span aria-hidden="true" className={`h-2.5 w-2.5 shrink-0 rounded-full ${status.dotClass}`} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="truncate font-semibold text-slate-950">{binding.model_name}</h3>
          <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${status.badgeClass}`}>{status.label}</span>
        </div>
        <p className="mt-1 text-sm text-slate-600">配置版本 {binding.config_version}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {isCurrent && binding.enabled ? <button type="button" disabled={busy} onClick={onDeactivate} className="rounded-lg border border-amber-200 px-3 py-2 text-sm font-medium text-amber-800 hover:bg-amber-50 disabled:opacity-40">停用</button> : null}
        {isCurrent && !binding.enabled ? <button type="button" disabled={busy} onClick={onReactivate} className="rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40">启用</button> : null}
        {binding.status === 'draft' ? <button type="button" disabled={busy} onClick={onTest} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-40">测试</button> : null}
        {binding.status === 'failed' ? <button type="button" disabled={busy} onClick={onTest} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-40">重新测试</button> : null}
        {binding.status === 'ready' ? <button type="button" disabled={busy} onClick={onActivate} className="rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40">启用</button> : null}
        {isDeletable ? <button type="button" disabled={busy} onClick={onDelete} className="rounded-lg px-2 py-2 text-sm text-slate-500 hover:bg-red-50 hover:text-red-700 disabled:opacity-40">删除</button> : null}
      </div>
    </article>
  )
}

function getConfirmationContent(confirmation: ConfirmAction) {
  if (confirmation?.kind === 'activate') {
    return {
      title: '启用此切题模型？',
      description: '启用后立即对后续导入任务生效；当前生效版本会转为已停用历史配置。',
      confirmLabel: '确认启用',
      busyLabel: '正在启用',
      danger: false,
    }
  }
  if (confirmation?.kind === 'deactivate') {
    return {
      title: '停用此切题模型？',
      description: '停用后新建导入会因没有可用切题模型而被拒绝；配置与历史记录保留，随时可恢复。',
      confirmLabel: '确认停用',
      busyLabel: '正在停用',
      danger: true,
    }
  }
  if (confirmation?.kind === 'reactivate') {
    return {
      title: '恢复此切题模型？',
      description: '恢复后立即对后续导入任务生效。',
      confirmLabel: '确认启用',
      busyLabel: '正在启用',
      danger: false,
    }
  }
  if (confirmation?.kind === 'delete') {
    return {
      title: '删除此配置？',
      description: confirmation.binding.status === 'active'
        ? '该配置正在使用中；删除后新建导入将无法切题，配置版本与历史记录会被删除，无法恢复。'
        : '此操作会删除该切题模型配置版本，无法恢复。',
      confirmLabel: '确认删除',
      busyLabel: '正在删除',
      danger: true,
    }
  }
  return { title: '', description: '', confirmLabel: '', busyLabel: '', danger: false }
}
