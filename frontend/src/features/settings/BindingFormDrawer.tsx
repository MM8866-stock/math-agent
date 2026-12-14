'use client'

import { useRef, useState } from 'react'
import {
  bindingTestTimeoutMs, createChatBindingDraft, createEmbeddingDraft,
  deleteModelBinding, deleteRetiredModelBindings, testModelBinding,
  type ActivateBindingDto, type ModelBindingDto, type ModelProviderDto,
} from '@/lib/api'
import { AssignmentDrawer, DiscardAssignment } from './AssignmentDrawer'
import { assignmentError, assignmentId, bindingIssue, isChatPurpose, type AssignmentSpec } from './assignmentSettings'
import { CropBindingConfirmation } from './CropBindingConfirmation'
import { cropControlClass, cropPrimaryClass, cropSecondaryClass } from './cropModelSettings'

type Step = 'select' | 'draft' | 'done'
type Confirmation =
  | { kind: 'discard' }
  | { kind: 'delete'; binding: ModelBindingDto }
  | { kind: 'rebuild'; binding: ModelBindingDto; questionCount: number }

const TESTABLE_DRAFT_STATUSES = new Set(['draft', 'failed'])
const DELETABLE_DRAFT_STATUSES = new Set(['draft', 'ready', 'failed'])

export function BindingFormDrawer({
  spec, current, resume, versions, providers, stale, rebuildActive, rebuildTargetId, onRefresh, onActivate, onClose,
}: {
  spec: AssignmentSpec
  current: ModelBindingDto | null
  resume?: ModelBindingDto
  versions: ModelBindingDto[]
  providers: ModelProviderDto[]
  stale: boolean
  rebuildActive: boolean
  rebuildTargetId?: string
  onRefresh: () => Promise<boolean>
  onActivate: (binding: ModelBindingDto, confirmRebuild: boolean) => Promise<ActivateBindingDto>
  onClose: () => void
}) {
  const { purpose, requiresImages } = spec
  const matches = (model: ModelProviderDto['models'][number]) =>
    isChatPurpose(purpose) ? model.supports_chat : model.supports_embeddings
  const preferred = (provider?: ModelProviderDto) => provider?.models.find(
    (model) => matches(model) && (!requiresImages || model.supports_images === true),
  )?.id ?? ''
  const configured = providers.filter((provider) => provider.enabled && provider.models.some(matches))
  const [initial] = useState(() => {
    const source = resume ?? current
    const provider = configured.find((item) => item.id === source?.provider_id) ?? configured[0]
    const model = provider?.models.find((item) => item.id === source?.model_name && matches(item))
    return {
      provider: resume?.provider_id ?? provider?.id ?? '',
      model: resume?.model_name ?? model?.id ?? preferred(provider),
    }
  })
  const [providerId, setProviderId] = useState(initial.provider)
  const [modelName, setModelName] = useState(initial.model)
  const [step, setStep] = useState<Step>(resume ? 'draft' : 'select')
  const [draftId, setDraftId] = useState(resume?.id)
  const [error, setError] = useState<string | null>(null)
  const [status, setStatus] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null)
  const busyRef = useRef(false)
  const provider = configured.find((item) => item.id === providerId)
  const models = provider?.models.filter(matches) ?? []
  const model = models.find((item) => item.id === modelName)
  const imageBlocked = Boolean(requiresImages && model && model.supports_images !== true)
  const dirty = step === 'select' && (providerId !== initial.provider || modelName !== initial.model)
  const blocked = stale || busy || rebuildActive
  const canSave = Boolean(model && !imageBlocked && !blocked && step === 'select')
  const draft = versions.find((item) => item.id === draftId)
  const issue = draft ? bindingIssue(draft, spec, providers) : null

  const requestClose = () => {
    if (busyRef.current) return
    if (dirty) setConfirmation({ kind: 'discard' })
    else onClose()
  }

  const execute = async (request: () => Promise<void>, reread = false) => {
    if (busyRef.current || (!reread && (stale || rebuildActive))) return
    busyRef.current = true
    setBusy(true)
    setError(null)
    try {
      await request()
    } catch (cause) {
      setStatus(null)
      setError(assignmentError(cause))
      await onRefresh()
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  const activate = async (binding: ModelBindingDto, confirmRebuild = false) => {
    setStatus('正在启用模型…')
    const hadPreviousChatVersion =
      isChatPurpose(purpose)
      && (current !== null || versions.some((item) => item.status === 'retired'))
    const result = await onActivate(binding, confirmRebuild)
    if (result.confirmation_question_count !== undefined) {
      setStatus('测试已通过，等待确认向量重建。')
      if (await onRefresh()) setConfirmation({ kind: 'rebuild', binding, questionCount: result.confirmation_question_count })
      return
    } else {
      let nextStatus = result.rebuild ? '向量重建已启动，完成后切换配置。' : '配置已启用。'
      if (result.activated && hadPreviousChatVersion) {
        try {
          const cleanup = await deleteRetiredModelBindings(purpose)
          if (cleanup.skipped_count > 0) {
            nextStatus = `配置已启用；另有 ${cleanup.skipped_count} 个旧版本仍被运行中任务占用，稍后可在「管理配置」删除。`
          } else if (cleanup.deleted_count > 0) {
            nextStatus = '配置已启用，已自动删除旧版本。'
          }
        } catch {
          // 旧版清理属于非阻断收尾；新配置已生效，失败时不覆盖启用结果
        }
      }
      setStatus(nextStatus)
      setStep('done')
    }
    await onRefresh()
  }

  const testAndActivate = async (binding: ModelBindingDto) => {
    setStatus('正在测试模型…')
    const tested = await testModelBinding(binding.id, binding.config_version, bindingTestTimeoutMs(binding.parameters))
    if (tested.status !== 'ready') throw new Error('测试未通过，请核对服务商和模型配置。')
    await activate(tested)
  }

  const save = (onlyDraft: boolean) => {
    if (!canSave) return
    void execute(async () => {
      setStatus('正在保存配置…')
      const payload = { provider_id: providerId, model_name: modelName }
      const created = await (isChatPurpose(purpose)
        ? createChatBindingDraft(purpose, payload)
        : createEmbeddingDraft(payload))
      setDraftId(created.id)
      setStep('draft')
      if (onlyDraft) {
        setStatus('草稿已保存，可在「管理配置」中测试并启用。')
        if (await onRefresh()) onClose()
      } else {
        await testAndActivate(created)
      }
    })
  }

  const confirmRebuild = (binding: ModelBindingDto) => {
    if (!draft || draft.config_version !== binding.config_version || draft.status !== 'ready') {
      setConfirmation(null)
      setStatus(null)
      setError('待启用配置已变化，请核对状态后重新启用。')
      return
    }
    return execute(async () => {
      setConfirmation(null)
      await activate(binding, true)
    })
  }

  const remove = (binding: ModelBindingDto) => {
    return execute(async () => {
      try {
        await deleteModelBinding(binding.id, binding.config_version, binding.status)
        setStatus('草稿已删除。')
        setStep('done')
        if (await onRefresh()) onClose()
      } finally {
        setConfirmation(null)
      }
    })
  }

  let confirmationContent
  if (confirmation?.kind === 'discard') {
    confirmationContent = <DiscardAssignment onCancel={() => setConfirmation(null)} onConfirm={onClose} />
  } else if (confirmation?.kind === 'delete' && !stale && !rebuildActive) {
    const { binding } = confirmation
    confirmationContent = <CropBindingConfirmation insideDrawer title="删除此草稿？" description="此草稿及其测试记录将被删除。" confirmLabel="确认删除" danger busy={busy} onCancel={() => setConfirmation(null)} onConfirm={() => remove(binding)} />
  } else if (confirmation?.kind === 'rebuild' && !stale && !rebuildActive) {
    const { binding, questionCount } = confirmation
    const currentAvailable = current?.enabled && current.namespace_state !== 'quarantined'
    confirmationContent = <CropBindingConfirmation
      insideDrawer
      title="确认向量重建？"
      description={`题库现有 ${questionCount} 道题，启用后将触发后台全量重建。${currentAvailable ? '重建期间继续使用当前配置。' : '重建完成后切换至新配置。'}`}
      confirmLabel="确认启用"
      busy={busy}
      onCancel={() => { setConfirmation(null); setStatus('已保存待启用配置。') }}
      onConfirm={() => confirmRebuild(binding)}
    />
  }

  return <AssignmentDrawer
    title={`${spec.title} · ${resume ? '继续配置' : current ? '更换模型' : '配置模型'}`}
    onClose={requestClose} busy={busy} dirty={dirty} confirmation={confirmationContent} returnFocusId={assignmentId(purpose)}
  >
    {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p>}
    {status && <p role="status" className="rounded-lg bg-slate-50 p-3 text-sm text-slate-800">{status}</p>}
    {stale && <div className="flex flex-wrap items-center gap-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
      <p role="status">配置列表刷新失败，请重新读取后再操作。</p>
      <button type="button" className={cropSecondaryClass} disabled={busy} onClick={() => void execute(async () => { await onRefresh() }, true)}>重新读取</button>
    </div>}
    <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); save(false) }}>
      {configured.length === 0 && <p role="status" className="text-sm text-amber-800">请先在「服务商与模型」配置可用的{isChatPurpose(purpose) ? '聊天' : '向量'}模型。</p>}
      <label className="grid gap-1.5 text-sm font-medium">服务商
        <select className={cropControlClass} value={provider?.id ?? ''} disabled={step !== 'select' || blocked} required onChange={(event) => {
          setProviderId(event.target.value)
          setModelName(preferred(configured.find((item) => item.id === event.target.value)))
        }}>
          <option value="">请选择服务商</option>
          {configured.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
      </label>
      <label className="grid gap-1.5 text-sm font-medium">模型
        <select className={cropControlClass} value={model?.id ?? ''} disabled={step !== 'select' || !provider || blocked} required onChange={(event) => setModelName(event.target.value)}>
          <option value="">请选择模型</option>
          {models.map((item) => {
            const label = item.alias || item.display_name || item.id
            return <option key={item.id} value={item.id}>
              {label}{label !== item.id ? ` · ${item.id}` : ''}{requiresImages && item.supports_images !== true ? '（未声明图片能力）' : ''}
            </option>
          })}
        </select>
      </label>
      {imageBlocked && <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">此角色需要能接收图片的模型。请在「服务商与模型」确认图片能力。</p>}
      {step === 'select' && <>
        <p className="text-sm text-slate-600">测试会发送真实请求，可能产生费用。{spec.activateImpact}</p>
        <div className="flex flex-wrap justify-end gap-2">
          <button type="button" className={cropSecondaryClass} disabled={!canSave} onClick={() => save(true)}>仅保存草稿</button>
          <button type="submit" className={cropPrimaryClass} disabled={!canSave}>测试并启用</button>
        </div>
      </>}
    </form>
    {step === 'draft' && !busy && <>
      {issue && <p className="text-sm text-amber-900">{issue}</p>}
      {draft && TESTABLE_DRAFT_STATUSES.has(draft.status) && <p className="text-sm text-slate-600">测试会发送真实请求，可能产生费用。</p>}
      {draft?.status === 'testing' && <p role="status" className="text-sm text-slate-600">服务商仍在处理测试请求。</p>}
      <div className="flex flex-wrap justify-end gap-2">
        {draft && DELETABLE_DRAFT_STATUSES.has(draft.status) && draft.id !== rebuildTargetId && <button type="button" className={cropSecondaryClass} disabled={blocked} onClick={() => setConfirmation({ kind: 'delete', binding: draft })}>删除此草稿</button>}
        {!stale && (!draft || draft.status === 'testing') && <button type="button" className={cropSecondaryClass} onClick={() => void execute(async () => { await onRefresh() }, true)}>重新读取</button>}
        {draft && TESTABLE_DRAFT_STATUSES.has(draft.status) && <button type="button" className={cropPrimaryClass} disabled={blocked || Boolean(issue)} onClick={() => void execute(() => testAndActivate(draft))}>
          {draft.status === 'failed' ? '重试测试' : '测试并启用'}
        </button>}
        {draft?.status === 'ready' && <button type="button" className={cropPrimaryClass} disabled={blocked || Boolean(issue)} onClick={() => void execute(() => activate(draft))}>启用配置</button>}
      </div>
    </>}
  </AssignmentDrawer>
}
