// 模块职责：前端业务功能模块（frontend/src/features/settings/ChatBindingPanel.tsx）。
/**
 * 模块职责：对话类模型用途的绑定面板（切题、题目定位、视觉识别与逐题文本识别共用）。
 */

'use client'

import { useState, type ReactNode } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  activateModelBinding,
  restoreRecognitionInheritance,
  bindingTestTimeoutMs,
  createChatBindingDraft,
  deactivateModelBinding,
  reactivateModelBinding,
  deleteModelBinding,
  testModelBinding,
  type ChatBindingPurpose,
  type ModelBindingDto,
  type ModelBindingPurposeDto,
  type ModelProviderDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toBindingStatusView } from '@/lib/view-models/settings'
import { FallbackDialog } from './FallbackDialog'
import { ProcessPolicySettings } from './ProcessPolicySettings'

type ConfirmAction =
  | { kind: 'inherit'; binding: ModelBindingDto }
  | { kind: 'activate'; binding: ModelBindingDto }
  | { kind: 'deactivate'; binding: ModelBindingDto }
  | { kind: 'reactivate'; binding: ModelBindingDto }
  | { kind: 'delete'; binding: ModelBindingDto }
  | null

/** 每个对话补全用途各自的文案；结构复用，措辞不共用。 */
export interface ChatBindingCopy {
  /** 用途名，用于标题与确认弹窗，例如「切题模型」「题目定位模型」。 */
  noun: string
  heading: string
  description: string
  empty: string
  /** 模型下拉框的字段名。 */
  modelField: string
  activateImpact: string
  deactivateImpact: string
  deleteImpact: string
  /** 该用途必须能接收图片时才传；用于标记与提醒不支持图片的模型。 */
  imageWarning?: string
}

interface ChatBindingPanelProps {
  purpose: ChatBindingPurpose
  purposeDto: ModelBindingPurposeDto | null
  providers: ModelProviderDto[]
  copy: ChatBindingCopy
  /** 说明该用途当前实际生效的模型（例如未配置时沿用切题模型）。 */
  note?: ReactNode
  onRefresh: () => Promise<void>
}

/** 绑定行的图片能力只看服务商配置里的模型能力标记：这是流水线判定的同一来源。 */
function modelImagesOk(
  providers: ModelProviderDto[],
  providerId: string,
  modelId: string,
): boolean {
  return providers
    .find((provider) => provider.id === providerId)
    ?.models.find((model) => model.id === modelId)
    ?.supports_images === true
}

function modelLabel(model: { alias?: string | null; display_name?: string | null; id: string }) {
  return model.alias || model.display_name || model.id
}

/** 渲染某个用途的绑定列表与操作：新建草稿、测试、启用/停用与删除。 */
export function ChatBindingPanel({
  purpose,
  purposeDto,
  providers,
  copy,
  note,
  onRefresh,
}: ChatBindingPanelProps) {
  const [editing, setEditing] = useState(false)
  const [providerId, setProviderId] = useState('')
  const [modelName, setModelName] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirmation, setConfirmation] = useState<ConfirmAction>(null)
  const [fallbackBinding, setFallbackBinding] = useState<ModelBindingDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const canInherit = purpose === 'question_recognize_independent' || purpose === 'question_recognition_compare' || purpose === 'question_recognition_recheck'
  const active = purposeDto?.active || null
  const versions = purposeDto?.versions || []
  // 元数据的图片能力随题目材料校验，不是配置级门禁；文本题仍可使用文本模型。
  const requiresImages = Boolean(copy.imageWarning) && purpose !== 'metadata_analyze' && purpose !== 'metadata_review'
  const configuredChatProviders = providers.filter(
    (provider) => provider.enabled && provider.models.some((model) => model.supports_chat),
  )
  const chosenProvider = configuredChatProviders.find((provider) => provider.id === providerId)
  const configuredChatModels = (chosenProvider?.models || []).filter((model) => model.supports_chat)
  const chosenModelImagesOk = providerId && modelName
    ? modelImagesOk(providers, providerId, modelName)
    : false

  const refreshAfterMutation = async (completed = true) => {
    try {
      await onRefresh()
      return true
    } catch {
      setNotice(completed
        ? '操作已完成，但配置列表刷新失败，请刷新页面确认最新状态。'
        : '配置列表刷新失败，请刷新页面确认最新状态。')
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
      setError(view.conflict
        ? '配置已被其他管理员更新，已刷新配置列表并保留当前输入，请确认后重试。'
        : view.message)
      // 失败的测试同样已经写入后端状态（草稿会转为失败，但 config_version 不变）；
      // 不刷新就会一直显示旧状态，管理员会误以为配置还没被测试过。
      await refreshAfterMutation(false)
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
    if (requiresImages && !chosenModelImagesOk) {
      setError(copy.imageWarning || '模型必须支持图片。')
      return
    }
    const succeeded = await run(() =>
      createChatBindingDraft(purpose, { provider_id: providerId, model_name: modelName.trim() }),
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
    if (confirmation.kind === 'inherit' && canInherit) {
      if (await run(() => restoreRecognitionInheritance(purpose, confirmation.binding.config_version))) setConfirmation(null)
    }
    if (confirmation.kind === 'activate') await activate(confirmation.binding)
    if (confirmation.kind === 'deactivate') await deactivate(confirmation.binding)
    if (confirmation.kind === 'reactivate') await reactivate(confirmation.binding)
    if (confirmation.kind === 'delete') await deleteBinding(confirmation.binding)
  }

  const confirmationContent = getConfirmationContent(confirmation, copy)

  return (
    <section aria-label={copy.heading} className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">{copy.heading}</h2>
          <p className="mt-1 text-sm text-slate-600">{copy.description}</p>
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
      {note ? <div className="rounded-lg bg-slate-50 p-3">{note}</div> : null}
      {canInherit && active ? <button type="button" disabled={busy} onClick={() => setConfirmation({ kind: 'inherit', binding: active })}
        className="rounded-lg border border-slate-300 px-3 py-2 text-sm hover:bg-slate-50 active:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50">恢复继承</button> : null}

      <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white">
        {versions.length > 0 ? versions.map((binding) => (
          <BindingRow
            key={binding.id}
            binding={binding}
            provider={providers.find((item) => item.id === binding.provider_id) ?? null}
            isCurrent={binding.id === active?.id}
            busy={busy}
            imagesOk={requiresImages
              ? modelImagesOk(providers, binding.provider_id, binding.model_name)
              : null}
            onTest={() => void run(() => testModelBinding(binding.id, binding.config_version, bindingTestTimeoutMs(binding.parameters)))}
            onActivate={() => setConfirmation({ kind: 'activate', binding })}
            onDeactivate={() => setConfirmation({ kind: 'deactivate', binding })}
            onReactivate={() => setConfirmation({ kind: 'reactivate', binding })}
            onFallback={() => setFallbackBinding(binding)}
            onDelete={() => setConfirmation({ kind: 'delete', binding })}
          />
        )) : (
          <div className="p-8 text-center text-sm text-slate-500">{copy.empty}</div>
        )}
      </div>

      {editing ? (
        <section className="rounded-2xl border border-blue-200 bg-blue-50/40 p-4">
          <div className="flex items-center justify-between gap-3">
            <h3 className="font-semibold text-slate-950">添加{copy.noun}配置</h3>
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
              {copy.modelField}
              <select
                value={modelName}
                disabled={busy || !providerId}
                onChange={(event) => setModelName(event.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 font-normal"
              >
                <option value="">请选择</option>
                {configuredChatModels.map((model) => (
                  <option key={model.id} value={model.id}>
                    {modelLabel(model)}{requiresImages && model.supports_images !== true ? '（未声明图片能力）' : ''}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <p className="mt-3 text-xs text-slate-500">
            模型来自服务商配置中标记为“聊天”的模型；创建后需先测试通过才能启用。
          </p>
          {copy.imageWarning && modelName && !chosenModelImagesOk ? (
            <p role="status" className="mt-3 rounded-lg bg-amber-50 p-3 text-xs text-amber-800">
              {copy.imageWarning}
            </p>
          ) : null}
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

      <ProcessPolicySettings key={purpose} purpose={purpose} title={copy.noun} />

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
      {fallbackBinding ? (
        <FallbackDialog
          binding={fallbackBinding}
          providers={providers}
          requiresImages={requiresImages}
          onChanged={onRefresh}
          onClose={() => setFallbackBinding(null)}
        />
      ) : null}
    </section>
  )
}

function BindingRow({
  binding,
  provider,
  isCurrent,
  busy,
  imagesOk,
  onTest,
  onActivate,
  onDeactivate,
  onReactivate,
  onFallback,
  onDelete,
}: {
  binding: ModelBindingDto
  provider: ModelProviderDto | null
  isCurrent: boolean
  busy: boolean
  /** 该用途需要图片时为该绑定是否具备图片能力；不需要图片时为 null。 */
  imagesOk: boolean | null
  onTest: () => void
  onActivate: () => void
  onDeactivate: () => void
  onReactivate: () => void
  onFallback: () => void
  onDelete: () => void
}) {
  const status = toBindingStatusView(binding.status, isCurrent, binding.enabled)
  const providerUnavailable = !provider || !provider.enabled
  const providerIssue = !provider ? '服务商不存在' : !provider.enabled ? '服务商已停用' : null
  const isDeletable = ['draft', 'ready', 'failed', 'retired', 'active'].includes(binding.status)

  return (
    <article className={`flex flex-wrap items-center gap-x-4 gap-y-3 border-b border-slate-200 px-5 py-4 last:border-b-0 ${isCurrent ? 'bg-blue-50/60 ring-1 ring-inset ring-blue-500' : ''}`}>
      <span aria-hidden="true" className={`h-2.5 w-2.5 shrink-0 rounded-full ${status.dotClass}`} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="truncate font-semibold text-slate-950">{binding.model_name}</h3>
          <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${status.badgeClass}`}>{status.label}</span>
          {providerIssue ? <span className="rounded-full bg-amber-50 px-2.5 py-1 text-xs font-medium text-amber-800">{providerIssue}</span> : null}
          {imagesOk === true ? <span className="rounded-full bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-800">可识别图片</span> : null}
          {imagesOk === false ? <span className="rounded-full bg-amber-50 px-2.5 py-1 text-xs font-medium text-amber-800">未声明图片能力</span> : null}
          {binding.fallback ? <span className="rounded-full bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700">备用：{binding.fallback.model_name}</span> : null}
        </div>
        <p className="mt-1 text-sm text-slate-600">{provider?.name || '服务商不可用'} · 配置版本 {binding.config_version}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {isCurrent && binding.enabled ? <button type="button" disabled={busy} onClick={onDeactivate} className="rounded-lg border border-amber-200 px-3 py-2 text-sm font-medium text-amber-800 hover:bg-amber-50 disabled:opacity-40">停用</button> : null}
        {isCurrent && !binding.enabled ? <button type="button" disabled={busy || imagesOk === false || providerUnavailable} onClick={onReactivate} className="rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40">启用</button> : null}
        {binding.status === 'draft' ? <button type="button" disabled={busy || providerUnavailable} onClick={onTest} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-40">测试</button> : null}
        {binding.status === 'failed' ? <button type="button" disabled={busy || providerUnavailable} onClick={onTest} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-40">重新测试</button> : null}
        {/* 已测试（ready）与曾启用（retired）的非当前配置都能再次启用：同一配置版本可反复 A → B → A 切换，不生成新版本。 */}
        {!isCurrent && (binding.status === 'ready' || binding.status === 'retired') ? <button type="button" disabled={busy || imagesOk === false || providerUnavailable} onClick={onActivate} className="rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40">启用</button> : null}
        <button type="button" disabled={busy} onClick={onFallback} className="rounded-lg border border-slate-200 px-2.5 py-2 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-40">备用模型</button>
        {isDeletable ? <button type="button" disabled={busy} onClick={onDelete} className="rounded-lg px-2 py-2 text-sm text-slate-500 hover:bg-red-50 hover:text-red-700 disabled:opacity-40">删除</button> : null}
      </div>
    </article>
  )
}

function getConfirmationContent(confirmation: ConfirmAction, copy: ChatBindingCopy) {
  if (confirmation?.kind === 'inherit') return {
    title: '恢复继承当前视觉配置？', description: '退休当前独立覆盖并保留历史版本。仅后续新任务继承当前视觉配置，不改变在途任务。',
    confirmLabel: '确认恢复继承', busyLabel: '恢复中', danger: false,
  }
  if (confirmation?.kind === 'activate') {
    return {
      title: `启用此${copy.noun}？`,
      description: copy.activateImpact,
      confirmLabel: '确认启用',
      busyLabel: '正在启用',
      danger: false,
    }
  }
  if (confirmation?.kind === 'deactivate') {
    return {
      title: `停用此${copy.noun}？`,
      description: copy.deactivateImpact,
      confirmLabel: '确认停用',
      busyLabel: '正在停用',
      danger: true,
    }
  }
  if (confirmation?.kind === 'reactivate') {
    return {
      title: `恢复此${copy.noun}？`,
      description: '恢复后立即对后续导入任务生效。',
      confirmLabel: '确认启用',
      busyLabel: '正在启用',
      danger: false,
    }
  }
  if (confirmation?.kind === 'delete') {
    return {
      title: '删除此配置？',
      description: confirmation.binding.status === 'active' ? copy.deleteImpact : `此操作会删除该${copy.noun}配置版本，无法恢复。`,
      confirmLabel: '确认删除',
      busyLabel: '正在删除',
      danger: true,
    }
  }
  return { title: '', description: '', confirmLabel: '', busyLabel: '', danger: false }
}
