// 模块职责：前端业务功能模块（frontend/src/features/settings/FallbackDialog.tsx）。
/**
 * 模块职责：对话模型绑定的备用降级模型配置弹窗，用于查看、设置或清除已审批备用模型。
 */

'use client'

import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  deleteModelBindingFallback,
  getModelBindingFallback,
  upsertModelBindingFallback,
  type ModelBindingDto,
  type ModelBindingFallbackDto,
  type ModelProviderDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toPurposeLabel } from '@/lib/view-models/settings'

import { isFallbackAvailable } from './cropModelSettings'

interface FallbackDialogProps {
  binding: ModelBindingDto
  providers: ModelProviderDto[]
  requiresImages?: boolean
  onChanged?: () => Promise<void> | void
  onClose: () => void
}

/** 渲染备用降级模型配置弹窗：仅在主模型限流/5xx/传输故障时触发最多一次审批降级。 */
export function FallbackDialog({
  binding,
  providers,
  requiresImages = false,
  onChanged,
  onClose,
}: FallbackDialogProps) {
  const titleId = useId()
  const dialogRef = useRef<HTMLDialogElement>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [current, setCurrent] = useState<ModelBindingFallbackDto | null>(null)
  const [initial, setInitial] = useState<{ providerId: string; modelName: string }>({ providerId: '', modelName: '' })
  const [providerId, setProviderId] = useState('')
  const [modelName, setModelName] = useState('')
  const [discardOpen, setDiscardOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const eligibleProvidersRef = useRef<ModelProviderDto[]>([])

  const eligibleProviders = useMemo(
    () =>
      providers.filter(
        (provider) =>
          provider.enabled
          && provider.models.some(
            (model) =>
              model.supports_chat
              && (!requiresImages || model.supports_images === true)
              && !(provider.id === binding.provider_id && model.id === binding.model_name),
          ),
      ),
    [binding.model_name, binding.provider_id, providers, requiresImages],
  )

  const selectedProvider = eligibleProviders.find((item) => item.id === providerId) ?? null
  const eligibleModels = useMemo(
    () =>
      (selectedProvider?.models ?? []).filter(
        (model) =>
          model.supports_chat
          && (!requiresImages || model.supports_images === true)
          && !(selectedProvider?.id === binding.provider_id && model.id === binding.model_name),
      ),
    [binding.model_name, binding.provider_id, requiresImages, selectedProvider],
  )
  const selectedModel = eligibleModels.find((item) => item.id === modelName) ?? null
  const canSubmit = Boolean(selectedProvider && selectedModel)
  const dirty = !loading && (providerId !== initial.providerId || modelName !== initial.modelName)
  const currentAvailable = isFallbackAvailable(current, providers, requiresImages)

  useEffect(() => {
    eligibleProvidersRef.current = eligibleProviders
  }, [eligibleProviders])

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const element = dialogRef.current
    element?.showModal()
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      element?.close()
      document.body.style.overflow = overflow
      if (previous?.isConnected) previous.focus()
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    void getModelBindingFallback(binding.id)
      .then((fallback) => {
        if (cancelled) return
        setCurrent(fallback)
        if (fallback) {
          setProviderId(fallback.provider_id)
          setModelName(fallback.model_name)
          setInitial({ providerId: fallback.provider_id, modelName: fallback.model_name })
        } else if (eligibleProvidersRef.current[0]) {
          const firstProvider = eligibleProvidersRef.current[0]
          const firstModel = firstProvider.models.find(
            (model) =>
              model.supports_chat
              && (!requiresImages || model.supports_images === true)
              && !(firstProvider.id === binding.provider_id && model.id === binding.model_name),
          )
          const nextInit = { providerId: firstProvider.id, modelName: firstModel?.id || '' }
          setProviderId(nextInit.providerId)
          setModelName(nextInit.modelName)
          setInitial(nextInit)
        }
      })
      .catch((cause) => {
        if (!cancelled) setError(toErrorView(cause).message)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => { cancelled = true }
  }, [binding.id, binding.model_name, binding.provider_id, requiresImages])

  const requestClose = () => {
    if (saving) return
    if (dirty) setDiscardOpen(true)
    else onClose()
  }

  const save = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canSubmit || !selectedProvider || !selectedModel) {
      setError('请选择可用的备用服务商与模型。')
      return
    }
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const saved = await upsertModelBindingFallback(binding.id, {
        provider_id: selectedProvider.id,
        model_name: selectedModel.id,
      })
      setCurrent(saved)
      setInitial({ providerId: saved.provider_id, modelName: saved.model_name })
      setNotice(`已保存备用模型：${saved.provider_name} · ${saved.model_name}`)
      await onChanged?.()
    } catch (cause) {
      setError(toErrorView(cause).message)
    } finally {
      setSaving(false)
    }
  }

  const remove = async () => {
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      await deleteModelBindingFallback(binding.id)
      setCurrent(null)
      setInitial({ providerId, modelName })
      setNotice('已清除备用降级模型。')
      await onChanged?.()
    } catch (cause) {
      setError(toErrorView(cause).message)
    } finally {
      setSaving(false)
    }
  }

  return createPortal(
    <dialog
      ref={dialogRef}
      aria-modal="true"
      aria-labelledby={titleId}
      className="m-auto w-full max-w-md rounded-xl border-0 bg-white p-5 text-slate-950 shadow-xl backdrop:bg-slate-950/35"
      onCancel={(event) => {
        event.preventDefault()
        if (discardOpen) setDiscardOpen(false)
        else requestClose()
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
      <div inert={discardOpen} aria-hidden={discardOpen || undefined}>
        <h2 id={titleId} className="text-base font-semibold text-slate-950">
          备用降级模型 · {toPurposeLabel(binding.purpose)}
        </h2>
        <p className="mt-1 text-sm text-slate-600">
          主模型（{binding.model_name}）遇到限流、5xx 或传输异常时，自动切到已审批的备用模型执行最多一次降级；不递归降级，不影响主配置版本。
        </p>

        {loading ? (
          <p role="status" className="mt-4 text-sm text-slate-500">正在读取备用模型配置…</p>
        ) : (
          <form className="mt-4 space-y-3" onSubmit={save}>
            <p className={`rounded-lg px-3 py-2 text-xs ${current && !currentAvailable ? 'bg-amber-50 text-amber-800' : 'bg-slate-50 text-slate-600'}`}>
              {current
                ? `当前备用：${current.provider_name} · ${current.model_name}${currentAvailable ? '' : '（当前不可用，运行时将跳过）'}`
                : '当前未配置备用模型（主模型故障时直接按重试策略处理）。'}
            </p>
            {eligibleProviders.length === 0 ? (
              <p role="status" className="rounded-lg bg-amber-50 p-3 text-xs text-amber-800">
                暂无可选的备用模型（需已启用服务商下不同于主模型的{requiresImages ? '可识别图片' : '对话'}模型）。
              </p>
            ) : null}
            <label className="block text-sm text-slate-700">
              备用服务商
              <select
                value={selectedProvider ? providerId : ''}
                disabled={saving || eligibleProviders.length === 0}
                onChange={(event) => {
                  const nextId = event.target.value
                  const nextProvider = eligibleProviders.find((item) => item.id === nextId)
                  const nextModel = nextProvider?.models.find(
                    (model) =>
                      model.supports_chat
                      && (!requiresImages || model.supports_images === true)
                      && !(nextProvider.id === binding.provider_id && model.id === binding.model_name),
                  )
                  setProviderId(nextId)
                  setModelName(nextModel?.id || '')
                  setError(null)
                }}
                className="mt-1 block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
              >
                <option value="">请选择服务商</option>
                {eligibleProviders.map((item) => (
                  <option key={item.id} value={item.id}>{item.name}</option>
                ))}
              </select>
            </label>
            <label className="block text-sm text-slate-700">
              备用模型
              <select
                value={selectedModel ? modelName : ''}
                disabled={saving || !selectedProvider}
                onChange={(event) => { setModelName(event.target.value); setError(null) }}
                className="mt-1 block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
              >
                <option value="">请选择模型</option>
                {eligibleModels.map((model) => (
                  <option key={model.id} value={model.id}>
                    {model.alias || model.display_name || model.id}
                  </option>
                ))}
              </select>
            </label>
            {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
            {notice ? <p role="status" className="text-sm text-emerald-800">{notice}</p> : null}
            <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
              {current ? (
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void remove()}
                  className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 hover:bg-red-50 disabled:opacity-50"
                >
                  清除备用
                </button>
              ) : <span />}
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={saving}
                  onClick={requestClose}
                  className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
                >
                  关闭
                </button>
                <button
                  type="submit"
                  disabled={saving || !canSubmit}
                  className="rounded-lg bg-slate-950 px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
                >
                  {saving ? '保存中…' : '保存备用模型'}
                </button>
              </div>
            </div>
          </form>
        )}
      </div>

      <ConfirmDialog
        open={discardOpen}
        title="放弃未保存的修改？"
        description="关闭弹窗会丢弃当前选择的备用模型，不影响已保存配置。"
        confirmLabel="放弃修改并关闭"
        danger
        onCancel={() => setDiscardOpen(false)}
        onConfirm={onClose}
      />
    </dialog>,
    document.body,
  )
}
