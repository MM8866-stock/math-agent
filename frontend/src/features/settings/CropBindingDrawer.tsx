'use client'

import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

import type { ModelBindingDto, ModelProviderDto } from '@/lib/api'

import { CropBindingConfirmation } from './CropBindingConfirmation'
import { SettingsHint } from './SettingsHint'
import { cropControlClass, cropPrimaryClass, cropSecondaryClass, type CropPurposeConfig } from './cropModelSettings'
import styles from './CropModelSettings.module.css'

export interface CropBindingEditor {
  config: CropPurposeConfig
  source: ModelBindingDto | null
}

interface CropBindingDrawerProps {
  editor: CropBindingEditor
  providers: ModelProviderDto[]
  busy: boolean
  stale: boolean
  onReload: () => void
  error: string | null
  notice: string | null
  onClose: () => void
  onSave: (providerId: string, modelName: string, keepOpen?: boolean) => Promise<boolean>
}

/** 仅编辑打开时的选中配置；父列表刷新不会重置本地输入。保存始终新建，不原地更新。 */
export function CropBindingDrawer({ editor, providers, busy, stale, onReload, error, notice, onClose, onSave }: CropBindingDrawerProps) {
  const { config, source } = editor
  const configured = providers.filter((provider) => provider.enabled && provider.models.some((model) => model.supports_chat))
  const [initial, setInitial] = useState(() => ({
    providerId: source?.provider_id || configured[0]?.id || '',
    modelName: source?.model_name || configured[0]?.models.find((model) => model.supports_chat)?.id || '',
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
  const models = selectedProvider?.models.filter((model) => model.supports_chat) || []
  const selectedModel = models.find((model) => model.id === modelName)
  const selectionUnavailable = Boolean(providerId && modelName && !selectedModel)
  const imageBlocked = Boolean(config.requiresImages && selectedModel && selectedModel.supports_images !== true)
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
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', beforeUnload)
    return () => window.removeEventListener('beforeunload', beforeUnload)
  }, [dirty, busy])

  const requestClose = () => {
    if (busy || submitting.current) return
    if (dirty) setDiscardOpen(true)
    else onClose()
  }

  const save = async (keepOpen = false) => {
    if (busy || stale || submitting.current) return
    if (!valid) { setValidation(imageBlocked ? config.imageWarning || '模型必须支持图片。' : '请选择已启用服务商中的聊天模型。'); return }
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
    } finally { submitting.current = false }
  }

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
      onCancel={(event) => { event.preventDefault(); if (!discardOpen) requestClose() }}
      onClick={(event) => {
        if (event.target !== event.currentTarget || discardOpen) return
        const bounds = event.currentTarget.getBoundingClientRect()
        if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) requestClose()
      }}
    >
      <form
        inert={discardOpen}
        aria-hidden={discardOpen || undefined}
        className="flex min-h-full flex-col"
        onSubmit={(event) => { event.preventDefault(); void save() }}
      >
        <header className="flex items-start justify-between gap-4 border-b border-slate-200 p-6">
          <div className="min-w-0">
            <p className="text-xs font-medium text-slate-500">{config.title}</p>
            <h2 id={titleId} className="mt-1 text-lg font-semibold">{source ? '编辑并另存新配置' : '添加模型配置'}</h2>
          </div>
          <button type="button" disabled={busy} onClick={requestClose} className={cropSecondaryClass} aria-label="关闭配置抽屉">关闭</button>
        </header>
        <div className="flex-1 space-y-5 p-6">
          <p id={descriptionId} className="text-sm leading-6 text-slate-600">
            {source ? '保存会另存为新配置，不修改旧配置，也不改变当前模型。' : '仅添加新配置，不改变当前模型。'}
            保存不会测试或启用；启用前需单独测试通过。
          </p>
          {dirty ? <p role="status" className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">有未保存修改</p> : null}
          {error || validation ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{validation || error}</p> : null}
          {notice ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{notice}</p> : null}
          {stale ? <button type="button" disabled={busy} onClick={onReload} className={cropSecondaryClass}>重新读取列表（保留输入）</button> : null}
          {configured.length === 0 ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">暂无可选服务商。请先在「服务商连接」启用服务商，并配置声明聊天能力的模型。</p> : null}
          <div className="flex items-center gap-2 text-sm font-medium text-slate-800">
            模型连接
            <SettingsHint label="模型连接说明">选择处理当前用途的服务商和模型。</SettingsHint>
          </div>
          <label className="grid gap-2 text-sm font-medium text-slate-800">
            服务商
            <select
              ref={providerField}
              value={selectedProvider ? providerId : ''}
              disabled={busy || configured.length === 0}
              required
              className={`${cropControlClass} w-full min-w-0 font-normal`}
              onChange={(event) => {
                const next = configured.find((provider) => provider.id === event.target.value)
                setProviderId(event.target.value)
                setModelName(next?.models.find((model) => model.supports_chat)?.id || '')
                setValidation(null)
              }}
            >
              <option value="">请选择服务商</option>
              {configured.map((provider) => <option key={provider.id} value={provider.id}>{provider.name}</option>)}
            </select>
          </label>
          <label className="grid gap-2 text-sm font-medium text-slate-800">
            模型
            <select
              value={selectedModel ? modelName : ''}
              disabled={busy || !selectedProvider}
              required
              className={`${cropControlClass} w-full min-w-0 font-normal`}
              onChange={(event) => { setModelName(event.target.value); setValidation(null) }}
            >
              <option value="">请选择模型</option>
              {models.map((model) => <option key={model.id} value={model.id}>
                {model.alias || model.display_name || model.id}{(model.alias || model.display_name) && (model.alias || model.display_name) !== model.id ? ` · ${model.id}` : ''}{config.requiresImages && model.supports_images !== true ? '（未声明图片能力）' : ''}
              </option>)}
            </select>
          </label>
          {selectionUnavailable ? <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">原选择 {modelName} 已不可用（服务商停用或模型未声明聊天能力）；当前输入已保留，请重新选择后另存。</p> : null}
          {config.imageWarning && selectedModel && selectedModel.supports_images !== true ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{config.imageWarning}</p> : null}
          {source ? <details className="rounded-lg border border-slate-200 p-3 text-xs text-slate-500">
            <summary className="cursor-pointer rounded font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600">原配置技术信息</summary>
            <dl className="mt-3 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-2">
              <dt>配置版本</dt><dd>{source.config_version}</dd>
              <dt>配置 ID</dt><dd className="break-all">{source.id}</dd>
              <dt>服务商 ID</dt><dd className="break-all">{source.provider_id}</dd>
            </dl>
          </details> : null}
        </div>
        <footer className="sticky bottom-0 flex flex-wrap justify-end gap-2 border-t border-slate-200 bg-white p-6">
          <button type="button" disabled={busy} onClick={requestClose} className={cropSecondaryClass}>取消</button>
          {!source ? (
            <button type="button" disabled={busy || stale || !valid} onClick={() => void save(true)} className={cropSecondaryClass}>
              {busy ? '保存中…' : '保存并继续添加'}
            </button>
          ) : null}
          <button type="submit" disabled={busy || stale || !valid || (Boolean(source) && !dirty)} className={cropPrimaryClass}>
            {busy ? '保存中…' : source ? '另存新配置' : '添加配置'}
          </button>
        </footer>
      </form>
      {discardOpen ? <CropBindingConfirmation
        insideDrawer
        title="放弃未保存的修改？"
        description="关闭抽屉会丢弃当前输入，不会修改旧配置或当前模型。"
        confirmLabel="放弃修改并关闭"
        danger
        onCancel={() => setDiscardOpen(false)}
        onConfirm={onClose}
      /> : null}
    </dialog>,
    document.body,
  )
}
