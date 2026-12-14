'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  activateModelBinding, deactivateModelBinding, deleteEmbeddingVectors,
  deleteModelBinding, deleteRetiredModelBindings, reactivateModelBinding,
  type ModelBindingDto, type ModelBindingPurposeDto, type ModelProviderDto,
} from '@/lib/api'
import { toBindingStatusView } from '@/lib/view-models/settings'
import { AssignmentDrawer, DiscardAssignment } from './AssignmentDrawer'
import {
  ASSIGNMENTS, assignmentError, assignmentId, bindingIssue, bindingLabel, getSlot, isChatPurpose,
  type AssignmentPurpose, type AssignmentSpec,
} from './assignmentSettings'
import { BindingFormDrawer } from './BindingFormDrawer'
import { CropBindingConfirmation } from './CropBindingConfirmation'
import { cropBindings, cropConfirmation, cropControlClass, cropPrimaryClass, cropSecondaryClass } from './cropModelSettings'
import { EmbeddingRebuildProgress, useEmbeddingRebuild } from './EmbeddingRebuildProgress'
import { FallbackDialog } from './FallbackDialog'
import { ProcessPolicySettings } from './ProcessPolicySettings'

export interface AssignmentNavigation {
  purpose?: AssignmentPurpose
}

type Drawer =
  | { kind: 'configure' | 'manage' | 'policy'; spec: AssignmentSpec }
  | { kind: 'resume' | 'fallback'; spec: AssignmentSpec; binding: ModelBindingDto }
type Action = {
  kind: 'reactivate' | 'deactivate' | 'delete' | 'cleanup' | 'delete_retired'
  spec: AssignmentSpec
  binding: ModelBindingDto
  retiredCount?: number
  opener: HTMLElement | null
}

const DRAFT_STATUSES = new Set(['draft', 'failed', 'ready'])
const DELETABLE_STATUSES = new Set([...DRAFT_STATUSES, 'retired', 'active'])

function badge(tone: 'success' | 'warning' | 'neutral') {
  const colors = {
    success: 'bg-emerald-50 text-emerald-800',
    warning: 'bg-amber-50 text-amber-900',
    neutral: 'bg-slate-100 text-slate-700',
  }
  return `inline-flex max-w-full rounded-full px-2 py-0.5 text-xs font-medium ${colors[tone]}`
}

export function AssignmentPanel({ purposes, providers, onRefresh, navigation, stale = false }: {
  purposes: ModelBindingPurposeDto[]
  providers: ModelProviderDto[]
  onRefresh: () => Promise<void>
  navigation?: AssignmentNavigation
  stale?: boolean
}) {
  const [drawer, setDrawer] = useState<Drawer | null>(null)
  const [managedId, setManagedId] = useState<string | null>(null)
  const [confirmation, setConfirmation] = useState<Action | null>(null)
  const [discardPolicy, setDiscardPolicy] = useState(false)
  const [dirtyPolicy, setDirtyPolicy] = useState(false)
  const [savingPolicy, setSavingPolicy] = useState(false)
  const [busy, setBusy] = useState(false)
  const [refreshFailed, setRefreshFailed] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const busyRef = useRef(false)
  const blockedByRefresh = stale || refreshFailed
  const purposesById = new Map(purposes.map((item) => [item.purpose, item]))
  const embedding = purposesById.get('question_embedding')

  const refreshOrThrow = useCallback(async () => {
    try {
      await onRefresh()
      setRefreshFailed(false)
    } catch (cause) {
      setRefreshFailed(true)
      throw cause
    }
  }, [onRefresh])
  const rebuild = useEmbeddingRebuild(embedding?.latest_rebuild, refreshOrThrow)
  const blocked = blockedByRefresh || busy || rebuild.busy
  const rebuildTarget = embedding?.versions.find((binding) => binding.id === rebuild.rebuild?.new_binding_id)

  useEffect(() => {
    if (!navigation?.purpose) return
    const target = document.getElementById(assignmentId(navigation.purpose))
    target?.focus({ preventScroll: true })
    target?.scrollIntoView?.({ block: 'nearest' })
  }, [navigation])

  const refresh = async () => {
    try {
      await refreshOrThrow()
      return true
    } catch {
      return false
    }
  }

  const activate = (binding: ModelBindingDto, confirmRebuild: boolean) => binding.purpose === 'question_embedding'
    ? rebuild.activate(binding, confirmRebuild)
    : activateModelBinding(binding.id, binding.config_version)

  const confirm = async ({ kind, spec, binding }: Action) => {
    if (blocked || busyRef.current || (spec.purpose === 'question_embedding' && rebuild.active)) return
    busyRef.current = true
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const { id, config_version: version } = binding
      switch (kind) {
        case 'reactivate':
          await reactivateModelBinding(id, version)
          setNotice('已恢复配置。')
          break
        case 'deactivate':
          await deactivateModelBinding(id, version)
          setNotice('已停用配置。')
          break
        case 'delete':
          await deleteModelBinding(id, version, binding.status)
          if (spec.purpose === 'question_embedding') rebuild.forgetTarget(id)
          setManagedId(null)
          setNotice('已删除配置。')
          break
        case 'delete_retired': {
          const result = await deleteRetiredModelBindings(spec.purpose)
          if (spec.purpose === 'question_embedding' && result.deleted_count > 0) {
            for (const item of cropBindings(purposesById.get(spec.purpose) ?? null)) {
              if (item.status === 'retired') rebuild.forgetTarget(item.id)
            }
          }
          setManagedId(null)
          if (result.skipped_count > 0) {
            setNotice(
              `已删除 ${result.deleted_count} 个旧版本；另有 ${result.skipped_count} 个旧版本仍在使用中（${result.skipped[0]?.reason ?? '请稍后再试'}）。`,
            )
          } else {
            setNotice(`已删除 ${result.deleted_count} 个旧版本。`)
          }
          break
        }
        case 'cleanup': {
          const result = await deleteEmbeddingVectors(id)
          setNotice(`已清理 ${result.deleted_vectors} 条旧版本向量。`)
          break
        }
      }
    } catch (cause) {
      setError(assignmentError(cause))
    } finally {
      await refresh()
      setConfirmation(null)
      busyRef.current = false
      setBusy(false)
    }
  }

  const reload = async () => {
    if (busyRef.current || rebuild.busy) return
    busyRef.current = true
    setBusy(true)
    if (await refresh()) {
      setError(null)
      setNotice('已重新读取模型配置。')
    }
    setBusy(false)
    busyRef.current = false
  }

  const openDrawer = (next: Drawer) => {
    setError(null)
    setNotice(null)
    if (next.kind === 'manage') setManagedId(null)
    setDrawer(next)
  }

  const closeDrawer = () => {
    if (dirtyPolicy) {
      setDiscardPolicy(true)
      return
    }
    setDrawer(null)
  }

  const queue = (kind: Action['kind'], spec: AssignmentSpec, binding: ModelBindingDto, retiredCount?: number) => {
    if (blocked) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setConfirmation({ kind, spec, binding, retiredCount, opener })
  }

  const selected = drawer && purposesById.get(drawer.spec.purpose)
  const versions = cropBindings(selected || null)
  const retiredBindings = versions.filter((binding) => binding.status === 'retired')
  const managed = versions.find((binding) => binding.id === managedId)
    ?? versions.find((binding) => DRAFT_STATUSES.has(binding.status))
    ?? versions[0]
  const drawerFocusId = drawer ? assignmentId(drawer.spec.purpose) : undefined
  const embeddingDrawer = drawer?.spec.purpose === 'question_embedding'
  const managedRebuildTarget = embeddingDrawer && managed?.id === rebuild.rebuild?.new_binding_id
  const canResume = managed && DRAFT_STATUSES.has(managed.status)
    && (!managedRebuildTarget || rebuild.rebuild?.status === 'cancelled')
  const canDelete = managed && DELETABLE_STATUSES.has(managed.status)
    && (!managedRebuildTarget || ['active', 'retired'].includes(managed.status))
  const managedBlocked = blocked || (embeddingDrawer && rebuild.active)

  const confirmationContent = confirmation && !blockedByRefresh && (() => {
    const { kind, spec, binding, retiredCount = 0 } = confirmation
    const custom = kind === 'cleanup'
      ? { title: '清理旧版本向量？', description: `将删除「${binding.model_name}」配置版本 ${binding.config_version} 写入的查重向量。`, confirmLabel: '确认清理', danger: true }
      : kind === 'delete_retired'
        ? {
            title: `删除全部 ${retiredCount} 个旧版本？`,
            description: spec.purpose === 'question_embedding'
              ? `将永久删除该角色全部 ${retiredCount} 个已停用旧配置及其关联向量与历史重建记录，无法恢复；仍被任务或未完成故障占用的版本会自动保留。`
              : `将永久删除该角色全部 ${retiredCount} 个已停用旧配置，无法恢复；仍被运行中任务占用的版本会自动保留。`,
            confirmLabel: '确认删除旧版',
            busyLabel: '删除中…',
            danger: true,
          }
        : kind === 'delete' && spec.purpose === 'question_embedding' && binding.status === 'retired'
          ? { title: '删除此配置？', description: '此操作会删除该旧配置、关联向量和已完成的重建记录，无法恢复。', confirmLabel: '确认删除', danger: true }
          : null
    return <CropBindingConfirmation
      {...(custom ?? cropConfirmation({ kind: kind === 'cleanup' || kind === 'delete_retired' ? 'delete' : kind, config: spec, binding, isCurrent: binding.status === 'active' }))}
      insideDrawer={drawer?.kind === 'manage'}
      returnFocus={confirmation.opener}
      returnFocusId={assignmentId(spec.purpose)}
      busy={busy}
      onCancel={() => setConfirmation(null)}
      onConfirm={() => confirm(confirmation)}
    />
  })()

  const feedback = <>
    {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p>}
    {notice && <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</p>}
    {blockedByRefresh && <div className="flex flex-wrap items-center gap-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
      <p role="status">配置列表刷新失败，请重新读取后再操作。</p>
      <button type="button" className={cropSecondaryClass} disabled={busy || rebuild.busy} onClick={() => void reload()}>{drawer?.kind === 'policy' ? '重新读取模型配置' : '重新读取'}</button>
    </div>}
  </>

  return <section aria-label="业务模型分配" className="space-y-3">
    <div inert={Boolean(confirmationContent && !drawer)} className="space-y-3">
      {!drawer && feedback}
      {ASSIGNMENTS.map((spec) => {
        const { purpose, title } = spec
        const dto = purposesById.get(purpose)
        const { active, enabled, fallback, fallbackOk, issue, optionalInactive, inactiveLabel } = getSlot(spec, dto, providers)
        const label = active ? bindingLabel(active, providers) : null
        const displayStatus = active && !enabled ? inactiveLabel : issue ? '异常' : enabled ? '运行中' : inactiveLabel
        const isEmbedding = purpose === 'question_embedding'
        const slotBlocked = blocked || (isEmbedding && rebuild.active)
        const bindings = cropBindings(dto ?? null)
        const failedDraft = bindings.some((binding) => binding.status === 'failed' && (!isEmbedding || binding.id !== rebuild.rebuild?.new_binding_id))
        return <div key={purpose} className="space-y-2">
          <section
            id={assignmentId(purpose)}
            tabIndex={-1}
            aria-label={title}
            className="grid scroll-mt-4 items-center gap-3 rounded-xl border border-slate-200 bg-white p-3.5 focus:outline-2 focus:-outline-offset-2 focus:outline-blue-600 lg:grid-cols-[minmax(12rem,1fr)_minmax(10rem,0.9fr)_auto]"
          >
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-sm font-semibold text-slate-950">{title}</h2>
                {spec.optional && <span className={badge('neutral')}>按需可选</span>}
                <span className={badge(issue ? 'warning' : enabled ? 'success' : 'neutral')}>{displayStatus}</span>
              </div>
              <p className="mt-1 text-xs leading-5 text-slate-600">{spec.description}</p>
            </div>
            <div className="min-w-0 text-xs text-slate-600">
              {label ? <p className="break-words"><span className="font-medium text-slate-900">{label.model}</span> · {label.provider}</p> : <p>尚无模型</p>}
              {issue && <p className="mt-1 text-amber-900">{issue}</p>}
              {failedDraft && active && !optionalInactive && <p className="mt-1 text-amber-900">有失败草稿</p>}
              {fallback ? <p className={`mt-1 break-all ${badge(optionalInactive ? 'neutral' : fallbackOk ? 'success' : 'warning')}`}>
                {fallbackOk ? '备用' : '备用不可用'} · {fallback.model_name}
              </p> : !isEmbedding && active ? <p className="mt-1 text-slate-500">未配置备用</p> : null}
            </div>
            <div className="space-y-1.5 lg:text-right">
              <button type="button" className={cropPrimaryClass} disabled={slotBlocked} onClick={() => openDrawer({ kind: 'configure', spec })}>
                {active ? '更换模型' : '配置模型'}
              </button>
              <div className="flex flex-wrap gap-1 lg:justify-end">
                {!isEmbedding && active && <button type="button" className={cropSecondaryClass} disabled={blocked} onClick={() => openDrawer({ kind: 'fallback', spec, binding: active })}>备用模型</button>}
                {!isEmbedding && <button type="button" className={cropSecondaryClass} onClick={() => openDrawer({ kind: 'policy', spec })}>思考强度</button>}
                {active && <button type="button" className={cropSecondaryClass} disabled={slotBlocked || (!active.enabled && Boolean(bindingIssue(active, spec, providers)))} onClick={() => queue(active.enabled ? 'deactivate' : 'reactivate', spec, active)}>
                  {active.enabled ? '停用' : '恢复启用'}
                </button>}
                {bindings.length > 0 && <button type="button" className={cropSecondaryClass} onClick={() => openDrawer({ kind: 'manage', spec })}>
                  管理配置
                </button>}
              </div>
            </div>
          </section>
          {isEmbedding && <EmbeddingRebuildProgress controller={rebuild} disabled={blocked} target={rebuildTarget && bindingLabel(rebuildTarget, providers).model} />}
        </div>
      })}
    </div>

    {!drawer && confirmationContent}
    {(drawer?.kind === 'configure' || drawer?.kind === 'resume') && <BindingFormDrawer
      key={drawer.kind === 'resume' ? drawer.binding.id : drawer.spec.purpose}
      spec={drawer.spec} current={selected?.active ?? null} resume={drawer.kind === 'resume' ? drawer.binding : undefined}
      versions={versions} providers={providers} stale={blockedByRefresh}
      rebuildActive={embeddingDrawer && rebuild.active}
      rebuildTargetId={embeddingDrawer ? rebuild.rebuild?.new_binding_id : undefined}
      onRefresh={refresh} onActivate={activate} onClose={closeDrawer}
    />}
    {drawer?.kind === 'manage' && <AssignmentDrawer
      title={`${drawer.spec.title} · 管理配置`} onClose={closeDrawer} busy={busy}
      confirmation={confirmationContent} returnFocusId={drawerFocusId}
    >
      {feedback}
      {managed ? <>
        <label className="grid gap-1.5 text-sm font-medium">选择要处理的配置
          <select className={cropControlClass} value={managed.id} onChange={(event) => setManagedId(event.target.value)} disabled={busy}>
            {versions.map((binding) => {
              const { model, provider } = bindingLabel(binding, providers)
              const status = toBindingStatusView(binding.status, binding.id === selected?.active?.id, binding.enabled)
              return <option key={binding.id} value={binding.id}>{model} · {provider} · {status.label} · v{binding.config_version}</option>
            })}
          </select>
        </label>
        {managedRebuildTarget && rebuild.rebuild && ['failed', 'queued', 'running', 'ready_to_switch'].includes(rebuild.rebuild.status) && <p className="text-sm text-slate-600">此配置关联当前向量重建，可在角色下方的重建进度中操作。</p>}
        <div className="flex flex-wrap gap-2">
          {canResume && <button type="button" className={cropPrimaryClass} disabled={managedBlocked} onClick={() => openDrawer({ kind: 'resume', spec: drawer.spec, binding: managed })}>继续配置</button>}
          {!embeddingDrawer && managed.fallback && <button type="button" className={cropSecondaryClass} disabled={blocked} onClick={() => openDrawer({ kind: 'fallback', spec: drawer.spec, binding: managed })}>备用模型</button>}
          {embeddingDrawer && managed.status === 'retired' && <button type="button" className={cropSecondaryClass} disabled={managedBlocked} onClick={() => queue('cleanup', drawer.spec, managed)}>清理向量</button>}
          {canDelete && <button type="button" className={cropSecondaryClass} disabled={managedBlocked} onClick={() => queue('delete', drawer.spec, managed)}>{DRAFT_STATUSES.has(managed.status) ? '删除此草稿' : '删除配置'}</button>}
          {retiredBindings.length > 0 && <button type="button" className={cropSecondaryClass} disabled={managedBlocked} onClick={() => queue('delete_retired', drawer.spec, retiredBindings[0], retiredBindings.length)}>{`删除全部旧版（${retiredBindings.length}）`}</button>}
        </div>
      </> : <p className="text-sm text-slate-600">暂无可管理的配置。</p>}
    </AssignmentDrawer>}
    {drawer?.kind === 'policy' && isChatPurpose(drawer.spec.purpose) && (() => {
      const activeBinding = selected?.active ?? null
      const activeProvider = activeBinding ? providers.find((item) => item.id === activeBinding.provider_id) : undefined
      const activeModel = activeBinding ? activeProvider?.models.find((item) => item.id === activeBinding.model_name) ?? null : null
      return <AssignmentDrawer
        title={`${drawer.spec.title} · 思考强度`} onClose={closeDrawer} dirty={dirtyPolicy} busy={savingPolicy} returnFocusId={drawerFocusId}
        confirmation={discardPolicy ? <DiscardAssignment onCancel={() => setDiscardPolicy(false)} onConfirm={() => {
          setDirtyPolicy(false)
          setDiscardPolicy(false)
          setDrawer(null)
        }} /> : null}
      >
        {blockedByRefresh && feedback}
        <ProcessPolicySettings
          stale={blockedByRefresh}
          purpose={drawer.spec.purpose}
          title={drawer.spec.title}
          model={activeModel}
          modelName={activeBinding?.model_name ?? null}
          onDirtyChange={setDirtyPolicy}
          onSavingChange={setSavingPolicy}
        />
      </AssignmentDrawer>
    })()}
    {drawer?.kind === 'fallback' && <FallbackDialog
      binding={versions.find((binding) => binding.id === drawer.binding.id) ?? drawer.binding}
      providers={providers} requiresImages={drawer.spec.requiresImages} stale={blockedByRefresh} onChanged={refreshOrThrow}
      bindingMissing={!versions.some((binding) => binding.id === drawer.binding.id)}
      onClose={closeDrawer}
    />}
  </section>
}
