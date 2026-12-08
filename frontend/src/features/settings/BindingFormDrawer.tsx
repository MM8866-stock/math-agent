'use client'

import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

import type { ModelBindingDto, ModelProviderDto } from '@/lib/api'

import { CropBindingConfirmation } from './CropBindingConfirmation'
import { SettingsHint } from './SettingsHint'
import {
  cropControlClass,
  cropPrimaryClass,
  cropSecondaryClass,
} from './cropModelSettings'
import styles from './CropModelSettings.module.css'

export interface BindingFormDrawerProps {
  /** 顶部小标题（例如「切题模型」「题目向量」「派生检索向量」）。 */
  eyebrow: string
  /** 抽屉主标题，未传时按 source 自动给「添加模型配置 / 编辑并另存新配置」。 */
  title?: string
  /** 模型下拉字段的 label（便于与各用途措辞和测试对齐）。 */
  modelFieldLabel: string
  /** 服务商下拉字段的 label，默认「服务商」。 */
  providerFieldLabel?: string
  /** 能力筛选模式：chat 过滤聊天模型，embedding 过滤向量模型。 */
  capability: 'chat' | 'embedding'
  /** 顶部说明文案，说明新建/另存的副作用边界。 */
  helperText: string
  /** 缺少可用服务商时的引导文案。 */
  emptyProvidersText: string
  /** 是否强制要求图片能力。 */
  requiresImages?: boolean
  /** 未声明图片能力时的提示文案。 */
  imageWarning?: string
  /** 基于已有配置另存新配置时传入原配置，新建时为 null。 */
  source: ModelBindingDto | null
  providers: ModelProviderDto[]
  busy: boolean
  error: string | null
  notice: string | null
  onClose: () => void
  onSave: (providerId: string, modelName: string, keepOpen?: boolean) => Promise<boolean>
}

function modelMatchesCapability(
  model: ModelProviderDto['models'][number],
  capability: 'chat' | 'embedding',
): boolean {
  return capability === 'chat' ? model.supports_chat : model.supports_embeddings
}

function formatModelOption(
  model: ModelProviderDto['models'][number],
  requiresImages: boolean,
): string {
  const label = model.alias || model.display_name || model.id
  const suffix = label !== model.id ? ` · ${model.id}` : ''
  const imageHint = requiresImages && model.supports_images !== true ? '（未声明图片能力）' : ''
  return `${label}${suffix}${imageHint}`
}

/** 与裁剪模型抽屉对齐的通用绑定配置抽屉：右侧滑出、支持新建与另存新配置、保留未保存修改保护。 */
export function BindingFormDrawer({
  eyebrow,
  title,
  modelFieldLabel,
  providerFieldLabel = '服务商',
  capability,
  helperText,
  emptyProvidersText,
  requiresImages = false,
  imageWarning,
  source,
  providers,
  busy,
  error,
  notice,
  onClose,
  onSave,
}: BindingFormDrawerProps) {
  const configured = providers.filter(
    (provider) => provider.enabled && provider.models.some((model) => modelMatchesCapability(model, capability)),
  )
  const [initial, setInitial] = useState(() => ({
    providerId: source?.provider_id || configured[0]?.id || '',
    modelName:
      source?.model_name
      || configured[0]?.models.find((model) => modelMatchesCapability(model, capability))?.id
      || '',
  }))
  const [providerId, setProviderId] = useState(initial.providerId)
  const [modelName, setModelName] = useState(initial.modelName)
  const [discardOpen, setDiscardOpen] = useState(false)
  const [validation, setValidation] = useState<string | null>(null)
  const submitting = useRef(false)
  const dialog = useRef<HTMLDialogElement>(null)
  const providerField = useRef<HTMLSelectElement>(null)
  const titleId = useId()
  const descriptionId = useId()

  const dirty = providerId !== initial.providerId || modelName !== initial.modelName
  const selectedProvider = configured.find((provider) => provider.id === providerId)
  const models = selectedProvider?.models.filter((model) => modelMatchesCapability(model, capability)) || []
  const selectedModel = models.find((model) => model.id === modelName)
  const selectionUnavailable = Boolean(providerId && modelName && !selectedModel)
  const imageBlocked = Boolean(requiresImages && selectedModel && selectedModel.supports_images !== true)
  const valid = Boolean(selectedProvider && selectedModel && !imageBlocked)

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const element = dialog.current
    element?.showModal()
    providerField.current?.focus()
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      element?.close()
      document.body.style.overflow = overflow
      if (previous?.isConnected) previous.focus()
    }
  }, [])

  useEffect(() => {
    if (!dirty && !busy) return
    const beforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', beforeUnload)
    return () => window.removeEventListener('beforeunload', beforeUnload)
  }, [dirty, busy])

  const requestClose = () => {
    if (busy || submitting.current) return
    if (dirty) setDiscardOpen(true)
    else onClose()
  }

  const save = async (keepOpen = false) => {
    if (busy || submitting.current) return
    if (!valid) {
      setValidation(
        imageBlocked
          ? imageWarning || '模型必须支持图片。'
          : capability === 'chat'
            ? '请选择已启用服务商中的聊天模型。'
            : '请选择已启用服务商中的向量模型。',
      )
      return
    }
    submitting.current = true
    setValidation(null)
    try {
      if (await onSave(providerId, modelName, keepOpen)) {
        if (keepOpen) {
          setModelName('')
          setInitial({ providerId, modelName: '' })
        } else {
          onClose()
        }
      }
    } finally {
      submitting.current = false
    }
  }

  const resolvedTitle = title || (source ? '编辑并另存新配置' : '添加模型配置')

  return createPortal(
    <dialog
      ref={dialog}
      aria-labelledby={titleId}
      aria-describedby={descriptionId}
      aria-modal="true"
      className={`${styles.drawer} fixed inset-y-0 left-auto right-0 m-0 h-dvh max-h-dvh w-full max-w-lg border-0 bg-white p-0 text-slate-950 shadow-2xl backdrop:bg-slate-950/35`}
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || event.defaultPrevented) return
        event.preventDefault()
        event.stopPropagation()
        if (discardOpen) setDiscardOpen(false)
        else requestClose()
      }}
      onCancel={(event) => {
        event.preventDefault()
        if (!discardOpen) requestClose()
      }}
      onClick={(event) => {
        if (event.target !== event.currentTarget || discardOpen) return
        const bounds = event.currentTarget.getBoundingClientRect()
        if (
          event.clientX < bounds.left
          || event.clientX > bounds.right
          || event.clientY < bounds.top
          || event.clientY > bounds.bottom
        ) {
          requestClose()
        }
      }}
    >
      <form
        inert={discardOpen}
        aria-hidden={discardOpen || undefined}
        className="flex min-h-full flex-col"
        onSubmit={(event) => {
          event.preventDefault()
          void save(false)
        }}
      >
        <header className="flex items-start justify-between gap-4 border-b border-slate-200 p-6">
          <div className="min-w-0">
            <p className="text-xs font-medium text-slate-500">{eyebrow}</p>
            <h2 id={titleId} className="mt-1 text-lg font-semibold">{resolvedTitle}</h2>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={requestClose}
            className={cropSecondaryClass}
            aria-label="关闭配置抽屉"
          >
            关闭
          </button>
        </header>

        <div className="flex-1 space-y-5 p-6">
          <p id={descriptionId} className="text-sm leading-6 text-slate-600">
            {source ? '保存会另存为新配置，不修改旧配置，也不改变当前模型。' : '仅添加新配置，不改变当前模型。'}
            {helperText}
          </p>
          {dirty ? <p role="status" className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">有未保存修改</p> : null}
          {error || validation ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{validation || error}</p> : null}
          {notice ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{notice}</p> : null}
          {configured.length === 0 ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{emptyProvidersText}</p> : null}

          <div className="flex items-center gap-2 text-sm font-medium text-slate-800">
            模型连接
            <SettingsHint label="模型连接说明">选择处理当前用途的服务商和模型。</SettingsHint>
          </div>

          <label className="grid gap-2 text-sm font-medium text-slate-800">
            {providerFieldLabel}
            <select
              ref={providerField}
              value={selectedProvider ? providerId : ''}
              disabled={busy || configured.length === 0}
              required
              className={`${cropControlClass} w-full min-w-0 font-normal`}
              onChange={(event) => {
                const next = configured.find((provider) => provider.id === event.target.value)
                setProviderId(event.target.value)
                setModelName(
                  next?.models.find((model) => modelMatchesCapability(model, capability))?.id || '',
                )
                setValidation(null)
              }}
            >
              <option value="">请选择服务商</option>
              {configured.map((provider) => (
                <option key={provider.id} value={provider.id}>{provider.name}</option>
              ))}
            </select>
          </label>

          <label className="grid gap-2 text-sm font-medium text-slate-800">
            {modelFieldLabel}
            <select
              value={selectedModel ? modelName : ''}
              disabled={busy || !selectedProvider}
              required
              className={`${cropControlClass} w-full min-w-0 font-normal`}
              onChange={(event) => {
                setModelName(event.target.value)
                setValidation(null)
              }}
            >
              <option value="">请选择模型</option>
              {models.map((model) => (
                <option key={model.id} value={model.id}>
                  {formatModelOption(model, requiresImages)}
                </option>
              ))}
            </select>
          </label>

          {selectionUnavailable ? (
            <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">
              原选择 {modelName} 已不可用（服务商停用或模型未声明{capability === 'chat' ? '聊天' : '向量'}能力）；当前输入已保留，请重新选择后另存。
            </p>
          ) : null}

          {imageWarning && selectedModel && selectedModel.supports_images !== true ? (
            <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">
              {imageWarning}
            </p>
          ) : null}

          {source ? (
            <details className="rounded-lg border border-slate-200 p-3 text-xs text-slate-500">
              <summary className="cursor-pointer rounded font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600">
                原配置技术信息
              </summary>
              <dl className="mt-3 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-2">
                <dt>配置版本</dt><dd>{source.config_version}</dd>
                <dt>配置 ID</dt><dd className="break-all">{source.id}</dd>
                <dt>服务商 ID</dt><dd className="break-all">{source.provider_id}</dd>
              </dl>
            </details>
          ) : null}
        </div>

        <footer className="sticky bottom-0 flex flex-wrap justify-end gap-2 border-t border-slate-200 bg-white p-6">
          <button type="button" disabled={busy} onClick={requestClose} className={cropSecondaryClass}>取消</button>
          {!source ? (
            <button
              type="button"
              disabled={busy || !valid}
              onClick={() => void save(true)}
              className={cropSecondaryClass}
            >
              {busy ? '保存中…' : '保存并继续添加'}
            </button>
          ) : null}
          <button
            type="submit"
            disabled={busy || !valid || (Boolean(source) && !dirty)}
            className={cropPrimaryClass}
          >
            {busy ? '保存中…' : source ? '另存新配置' : '添加配置'}
          </button>
        </footer>
      </form>

      {discardOpen ? (
        <CropBindingConfirmation
          insideDrawer
          title="放弃未保存的修改？"
          description="关闭抽屉会丢弃当前输入，不会修改旧配置或当前模型。"
          confirmLabel="放弃修改并关闭"
          danger
          onCancel={() => setDiscardOpen(false)}
          onConfirm={onClose}
        />
      ) : null}
    </dialog>,
    document.body,
  )
}
