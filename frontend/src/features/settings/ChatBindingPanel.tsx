// 模块职责：前端业务功能模块（frontend/src/features/settings/ChatBindingPanel.tsx）。
/**
 * 模块职责：对话类模型用途的绑定面板（切题、题目初加工等共用），采用与裁剪模型页一致的表格 + 右侧抽屉模式。
 */

'use client'

import { useState, type ReactNode } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  activateModelBinding,
  bindingTestTimeoutMs,
  createChatBindingDraft,
  deactivateModelBinding,
  deleteModelBinding,
  reactivateModelBinding,
  restoreRecognitionInheritance,
  testModelBinding,
  type ChatBindingPurpose,
  type ModelBindingDto,
  type ModelBindingPurposeDto,
  type ModelProviderDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toBindingStatusView } from '@/lib/view-models/settings'

import { BindingFormDrawer } from './BindingFormDrawer'
import { FallbackDialog } from './FallbackDialog'
import { ProcessPolicySettings } from './ProcessPolicySettings'
import { SettingsHint } from './SettingsHint'
import {
  cropButtonClass,
  cropPrimaryClass,
  cropSecondaryClass,
  isFallbackAvailable,
} from './cropModelSettings'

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

function modelDisplayLabel(
  provider: ModelProviderDto | null,
  modelId: string,
): string {
  const model = provider?.models.find((item) => item.id === modelId)
  return model?.alias || model?.display_name || modelId
}

/** 渲染某个用途的绑定配置表格与抽屉：新建/另存草稿、测试、启用/停用、备用模型与删除。 */
export function ChatBindingPanel({
  purpose,
  purposeDto,
  providers,
  copy,
  note,
  onRefresh,
}: ChatBindingPanelProps) {
  const [drawerSource, setDrawerSource] = useState<ModelBindingDto | null | undefined>(undefined)
  const [busy, setBusy] = useState(false)
  const [confirmation, setConfirmation] = useState<ConfirmAction>(null)
  const [fallbackBinding, setFallbackBinding] = useState<ModelBindingDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const canInherit =
    purpose === 'question_recognize_independent'
    || purpose === 'question_recognition_compare'
    || purpose === 'question_recognition_recheck'
  const active = purposeDto?.active || null
  const versions = purposeDto?.versions || []
  // 元数据的图片能力随题目材料校验，不是配置级门禁；文本题仍可使用文本模型。
  const requiresImages = Boolean(copy.imageWarning) && purpose !== 'metadata_analyze' && purpose !== 'metadata_review'
  const configuredChatProviders = providers.filter(
    (provider) => provider.enabled && provider.models.some((model) => model.supports_chat),
  )

  const refreshAfterMutation = async (completed = true) => {
    try {
      await onRefresh()
      setStale(false)
      return true
    } catch {
      setStale(true)
      setNotice(completed
        ? '操作已完成，但配置列表刷新失败，请刷新页面确认最新状态。'
        : '配置列表刷新失败，请刷新页面确认最新状态。')
      return false
    }
  }

  const reloadList = async () => {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await onRefresh()
      setStale(false)
    } catch {
      setStale(true)
      setNotice('配置列表刷新失败，请刷新页面确认最新状态。')
    } finally {
      setBusy(false)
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

  const saveDraft = async (providerId: string, modelName: string) => {
    return run(() =>
      createChatBindingDraft(purpose, { provider_id: providerId, model_name: modelName.trim() }),
    )
  }

  const activate = async (binding: ModelBindingDto) => {
    await run(() => activateModelBinding(binding.id, binding.config_version))
    setConfirmation(null)
  }

  const deactivate = async (binding: ModelBindingDto) => {
    await run(() => deactivateModelBinding(binding.id, binding.config_version))
    setConfirmation(null)
  }

  const reactivate = async (binding: ModelBindingDto) => {
    await run(() => reactivateModelBinding(binding.id, binding.config_version))
    setConfirmation(null)
  }

  const deleteBinding = async (binding: ModelBindingDto) => {
    await run(() => deleteModelBinding(binding.id, binding.config_version, binding.status))
    setConfirmation(null)
  }

  const confirm = async () => {
    if (!confirmation) return
    if (confirmation.kind === 'inherit' && canInherit) {
      await run(() => restoreRecognitionInheritance(purpose, confirmation.binding.config_version))
      setConfirmation(null)
    }
    if (confirmation.kind === 'activate') await activate(confirmation.binding)
    if (confirmation.kind === 'deactivate') await deactivate(confirmation.binding)
    if (confirmation.kind === 'reactivate') await reactivate(confirmation.binding)
    if (confirmation.kind === 'delete') await deleteBinding(confirmation.binding)
  }

  const confirmationContent = getConfirmationContent(confirmation, copy)

  return (
    <section aria-label={copy.heading} className="space-y-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-lg font-semibold text-slate-950">{copy.heading}</h2>
            <SettingsHint label={`${copy.heading}说明`}>{copy.description}</SettingsHint>
          </div>
          <p className="mt-1 text-sm text-slate-600">{copy.description}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {canInherit && active ? (
            <button
              type="button"
              disabled={busy || stale}
              onClick={() => setConfirmation({ kind: 'inherit', binding: active })}
              className={cropSecondaryClass}
            >
              恢复继承
            </button>
          ) : null}
          <button
            type="button"
            disabled={busy || stale || configuredChatProviders.length === 0}
            onClick={() => {
              setError(null)
              setNotice(null)
              setDrawerSource(null)
            }}
            className={`${cropPrimaryClass} shrink-0 whitespace-nowrap`}
          >
            添加配置
          </button>
        </div>
      </header>

      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {notice ? (
        <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-800">
          <span>{notice}</span>
          {stale ? (
            <button type="button" disabled={busy} onClick={() => void reloadList()} className="rounded-md border border-amber-300 bg-white px-2.5 py-1 text-xs font-medium text-amber-900 hover:bg-amber-50 disabled:opacity-50">
              重新读取
            </button>
          ) : null}
        </div>
      ) : null}
      {note ? <div className="rounded-lg bg-slate-50 p-3">{note}</div> : null}

      <div className="rounded-xl border border-slate-200 bg-white">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] table-fixed border-collapse text-left text-sm">
            <caption className="sr-only">{copy.heading}列表</caption>
            <colgroup>
              <col className="w-[30%]" />
              <col className="w-[20%]" />
              <col className="w-[16%]" />
              <col className="w-[34%]" />
            </colgroup>
            <thead className="bg-slate-50 text-xs text-slate-500">
              <tr>
                {['模型', '服务商', '状态', '操作'].map((label) => (
                  <th scope="col" key={label} className="px-4 py-3 font-medium">{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {versions.length > 0 ? versions.map((binding) => {
                const fallbackAvailable = isFallbackAvailable(binding.fallback, providers, requiresImages)
                return (
                  <BindingRow
                    key={binding.id}
                    binding={binding}
                    provider={providers.find((item) => item.id === binding.provider_id) ?? null}
                    isCurrent={binding.id === active?.id}
                    busy={busy || stale}
                    fallbackAvailable={fallbackAvailable}
                    imagesOk={requiresImages
                      ? modelImagesOk(providers, binding.provider_id, binding.model_name)
                      : null}
                    onTest={() => void run(() => testModelBinding(binding.id, binding.config_version, bindingTestTimeoutMs(binding.parameters)))}
                    onEdit={() => {
                      setError(null)
                      setNotice(null)
                      setDrawerSource(binding)
                    }}
                    onActivate={() => setConfirmation({ kind: 'activate', binding })}
                    onDeactivate={() => setConfirmation({ kind: 'deactivate', binding })}
                    onReactivate={() => setConfirmation({ kind: 'reactivate', binding })}
                    onFallback={() => setFallbackBinding(binding)}
                    onDelete={() => setConfirmation({ kind: 'delete', binding })}
                  />
                )
              }) : (
                <tr>
                  <td colSpan={4} className="border-t border-slate-200 px-4 py-8 text-center text-sm text-slate-500">
                    {copy.empty}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <ProcessPolicySettings key={purpose} purpose={purpose} title={copy.noun} />

      {drawerSource !== undefined ? (
        <BindingFormDrawer
          eyebrow={copy.noun}
          title={drawerSource ? '编辑并另存新配置' : `添加${copy.noun}配置`}
          modelFieldLabel={copy.modelField}
          capability="chat"
          helperText="保存不会测试或启用；启用前需单独测试通过。"
          emptyProvidersText="暂无可选服务商。请先在「服务商连接」启用服务商，并配置声明聊天能力的模型。"
          requiresImages={requiresImages}
          imageWarning={copy.imageWarning}
          source={drawerSource}
          providers={providers}
          busy={busy}
          error={error}
          notice={notice}
          onClose={() => setDrawerSource(undefined)}
          onSave={saveDraft}
        />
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
  fallbackAvailable,
  imagesOk,
  onTest,
  onEdit,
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
  fallbackAvailable: boolean
  /** 该用途需要图片时为该绑定是否具备图片能力；不需要图片时为 null。 */
  imagesOk: boolean | null
  onTest: () => void
  onEdit: () => void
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
  const label = modelDisplayLabel(provider, binding.model_name)

  return (
    <tr className={`border-t border-slate-100 align-top hover:bg-slate-50/70 ${isCurrent ? 'bg-blue-50/40' : ''}`}>
      <td className="px-4 py-3">
        <p className="break-all font-medium text-slate-900">{label}</p>
        {label !== binding.model_name ? <p className="mt-0.5 break-all text-xs text-slate-500">{binding.model_name}</p> : null}
        <div className="mt-1 flex flex-wrap items-center gap-1.5">
          {binding.fallback ? (
            <span
              title={fallbackAvailable ? `已审批备用：${binding.fallback.provider_name} · ${binding.fallback.model_name}` : '已审批备用模型当前不可用（服务商停用、模型已移除或能力不满足），运行时将跳过'}
              className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${fallbackAvailable ? 'bg-indigo-50 text-indigo-700' : 'bg-amber-50 text-amber-800'}`}
            >
              {fallbackAvailable ? `备用：${binding.fallback.model_name}` : `备用不可用：${binding.fallback.model_name}`}
            </span>
          ) : null}
          {imagesOk === true ? (
            <span className="inline-flex rounded-full bg-sky-50 px-2 py-0.5 text-xs font-medium text-sky-800">
              可识别图片
            </span>
          ) : null}
          {imagesOk === false ? (
            <span className="inline-flex rounded-full bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-800">
              未声明图片能力
            </span>
          ) : null}
        </div>
      </td>
      <td className="px-4 py-3 text-slate-600">
        <p className="break-all">{provider?.name || '服务商不可用'}</p>
        <p className="mt-0.5 text-xs text-slate-500">配置版本 {binding.config_version}</p>
        {providerIssue ? <p className="mt-1 text-xs text-amber-800">{providerIssue}</p> : null}
      </td>
      <td className="px-4 py-3">
        <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium ${status.badgeClass}`}>
          <span aria-hidden="true" className={`size-1.5 rounded-full ${status.dotClass}`} />
          {status.label}
        </span>
      </td>
      <td className="px-3 py-2">
        <div className="flex flex-wrap items-center gap-1">
          {isCurrent && binding.enabled ? (
            <button type="button" disabled={busy} onClick={onDeactivate} className={`${cropButtonClass} text-amber-800`}>
              停用
            </button>
          ) : null}
          {isCurrent && !binding.enabled ? (
            <button
              type="button"
              disabled={busy || imagesOk === false || providerUnavailable}
              onClick={onReactivate}
              className={`${cropButtonClass} text-blue-700`}
            >
              启用
            </button>
          ) : null}
          {!isCurrent && (binding.status === 'ready' || binding.status === 'retired') ? (
            <button
              type="button"
              disabled={busy || imagesOk === false || providerUnavailable}
              onClick={onActivate}
              className={`${cropButtonClass} text-blue-700`}
            >
              启用
            </button>
          ) : null}
          {binding.status === 'draft' ? (
            <button type="button" disabled={busy || providerUnavailable} onClick={onTest} className={`${cropButtonClass} text-slate-700`}>
              测试
            </button>
          ) : null}
          {binding.status === 'failed' ? (
            <button type="button" disabled={busy || providerUnavailable} onClick={onTest} className={`${cropButtonClass} text-slate-700`}>
              重新测试
            </button>
          ) : null}
          <button type="button" disabled={busy} onClick={onEdit} className={`${cropButtonClass} text-slate-700`}>
            编辑
          </button>
          <button type="button" disabled={busy} onClick={onFallback} className={`${cropButtonClass} text-slate-700`}>
            备用模型
          </button>
          {isDeletable ? (
            <button type="button" disabled={busy} onClick={onDelete} className={`${cropButtonClass} text-red-700 hover:bg-red-50 active:bg-red-100`}>
              删除
            </button>
          ) : null}
        </div>
      </td>
    </tr>
  )
}

function getConfirmationContent(confirmation: ConfirmAction, copy: ChatBindingCopy) {
  if (confirmation?.kind === 'inherit') return {
    title: '恢复继承当前视觉配置？',
    description: '退休当前独立覆盖并保留历史版本。仅后续新任务继承当前视觉配置，不改变在途任务。',
    confirmLabel: '确认恢复继承',
    busyLabel: '恢复中',
    danger: false,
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
      description: confirmation.binding.status === 'active'
        ? copy.deleteImpact
        : `此操作会删除该${copy.noun}配置版本，无法恢复。`,
      confirmLabel: '确认删除',
      busyLabel: '正在删除',
      danger: true,
    }
  }
  return { title: '', description: '', confirmLabel: '', busyLabel: '', danger: false }
}
