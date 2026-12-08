'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { isAxiosError } from 'axios'

import {
  activateModelBinding, bindingTestTimeoutMs, createChatBindingDraft, deactivateModelBinding,
  deleteModelBinding, reactivateModelBinding, restoreRecognitionInheritance, testModelBinding,
  type ModelBindingPurposeDto, type ModelProviderDto,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

import { CropBindingConfirmation } from './CropBindingConfirmation'
import { CropBindingDrawer, type CropBindingEditor } from './CropBindingDrawer'
import { CropBindingTable } from './CropBindingTable'
import { FallbackDialog } from './FallbackDialog'
import { ProcessPolicySettings } from './ProcessPolicySettings'
import { SettingsHint } from './SettingsHint'
import {
  CROP_PAGE_SIZES, CROP_PURPOSES, cropActionSuccess, cropBindings, cropButtonClass, cropConfirmation,
  cropControlClass, cropModelInfo, cropPrimaryClass, cropSecondaryClass, isCropBindingEnabled, isRecognitionPurpose,
  type CropBindingAction, type CropBindingStatus, type CropPurpose,
} from './cropModelSettings'

interface CropModelTabProps {
  purposes: ModelBindingPurposeDto[]
  providers: ModelProviderDto[]
  splitPurpose: ModelBindingPurposeDto | null
  onRefresh: () => Promise<void>
}

/** 当前用途配置表与独立流程区；模型列表刷新只更新数据，不重建任何用途表单。 */
export function CropModelTab({ purposes, providers, splitPurpose, onRefresh }: CropModelTabProps) {
  const [purposeFilter, setPurposeFilter] = useState<CropPurpose | 'all'>('all')
  const [status, setStatus] = useState<CropBindingStatus>('enabled')
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState<number>(CROP_PAGE_SIZES[0])
  const [editor, setEditor] = useState<CropBindingEditor | null>(null)
  const [confirmation, setConfirmation] = useState<CropBindingAction | null>(null)
  const [fallbackTarget, setFallbackTarget] = useState<{ binding: ModelBindingPurposeDto['versions'][number]; requiresImages?: boolean } | null>(null)
  const [busy, setBusy] = useState(false)
  const [busyLabel, setBusyLabel] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const [policyPurpose, setPolicyPurpose] = useState<CropPurpose>('question_layout')
  const [dirtyPolicies, setDirtyPolicies] = useState<Partial<Record<CropPurpose, boolean>>>({})
  const busyRef = useRef(false)
  const alive = useRef(false)
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])

  const configs = CROP_PURPOSES.filter((config) => purposeFilter === 'all' || config.purpose === purposeFilter)
  const query = search.trim().toLocaleLowerCase()
  const scoped = configs.flatMap((config) => {
    const dto = purposes.find((item) => item.purpose === config.purpose) || null
    return cropBindings(dto).map((binding) => ({ config, dto, binding }))
  }).filter(({ binding }) => !query || cropModelInfo(binding, providers).searchText.includes(query))
  const enabledCount = scoped.filter(({ binding, dto }) => isCropBindingEnabled(binding, dto)).length
  const counts = { enabled: enabledCount, disabled: scoped.length - enabledCount }
  const filtered = scoped.filter(({ binding, dto }) => isCropBindingEnabled(binding, dto) === (status === 'enabled'))
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize))
  const currentPage = Math.min(page, pages)
  const entries = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize)
  const blocked = busy || stale

  const run = async (action: () => Promise<unknown>, label: string, success: string): Promise<boolean> => {
    if (busyRef.current || stale) return false
    busyRef.current = true
    setBusy(true); setBusyLabel(label); setError(null); setNotice(null)
    let succeeded = false
    let failure: unknown
    try {
      await action()
      succeeded = true
    } catch (cause) { failure = cause }
    // 测试失败也可能写入后端状态；任何操作结果都重新读取，不重置抽屉输入。
    let refreshed = true
    try { await onRefresh() } catch { refreshed = false }
    if (alive.current) {
      setStale(!refreshed)
      if (succeeded) setNotice(refreshed ? success : `${success} 配置列表刷新失败，请重新读取后再操作。`)
      else {
        const view = toErrorView(failure)
        const conflict = view.conflict || (isAxiosError(failure) && failure.response?.status === 409)
        setError(conflict
          ? `配置已被其他管理员更新，${refreshed ? '已刷新列表' : '列表刷新失败'}；当前编辑输入已保留，请确认后重试。`
          : view.message)
        if (!refreshed) setNotice('配置列表刷新失败，请重新读取后再操作。')
      }
      setBusy(false); setBusyLabel('')
    }
    busyRef.current = false
    return succeeded
  }

  const reload = async () => {
    if (busyRef.current) return
    busyRef.current = true; setBusy(true); setBusyLabel('正在读取配置…')
    try {
      await onRefresh()
      if (alive.current) { setStale(false); setError(null); setNotice('已重新读取模型配置，编辑输入与流程设置草稿保持不变。') }
    } catch {
      if (alive.current) { setStale(true); setError('读取配置失败，请稍后重试。') }
    } finally {
      busyRef.current = false
      if (alive.current) { setBusy(false); setBusyLabel('') }
    }
  }

  const openEditor = (next: CropBindingEditor) => {
    if (busyRef.current || stale) return
    setError(null); setNotice(null); setEditor(next)
  }
  const closeEditor = () => {
    setEditor(null)
    // 触发按钮因筛选或删除不再存在时，仍给键盘用户一个稳定的返回位置。
    requestAnimationFrame(() => { if (document.activeElement === document.body) heading.current?.focus() })
  }
  const saveDraft = async (providerId: string, modelName: string, keepOpen = false) => {
    if (!editor) return false
    const saved = await run(
      () => createChatBindingDraft(editor.config.purpose, { provider_id: providerId, model_name: modelName }),
      '正在保存新配置…',
      `${editor.config.title}：已添加新配置，尚未测试或启用；旧配置与当前模型未改变。`,
    )
    if (saved && alive.current && !keepOpen) {
      setPurposeFilter(editor.config.purpose); setPolicyPurpose(editor.config.purpose); setStatus('disabled'); setSearch(''); setPage(1)
    }
    return saved
  }
  const confirm = async () => {
    if (!confirmation || busyRef.current) return
    const action = confirmation
    const { binding, kind, config } = action
    const request = () => {
      if (kind === 'test') return testModelBinding(binding.id, binding.config_version, bindingTestTimeoutMs(binding.parameters))
      if (kind === 'activate') return activateModelBinding(binding.id, binding.config_version)
      if (kind === 'reactivate') return reactivateModelBinding(binding.id, binding.config_version)
      if (kind === 'deactivate') return deactivateModelBinding(binding.id, binding.config_version)
      if (kind === 'delete') return deleteModelBinding(binding.id, binding.config_version, binding.status)
      if (kind === 'inherit' && isRecognitionPurpose(config.purpose)) return restoreRecognitionInheritance(config.purpose, binding.config_version)
      return Promise.reject(new Error('Unsupported crop binding action'))
    }
    await run(request, cropConfirmation(action).busyLabel, cropActionSuccess(action))
    // 冲突后关闭旧版本确认框，要求从已刷新行再次显式选择，不自动重试。
    if (alive.current) {
      setConfirmation(null)
      requestAnimationFrame(() => { if (document.activeElement === document.body) heading.current?.focus() })
    }
  }
  const setPolicyDirty = useCallback((purpose: CropPurpose, dirty: boolean) => {
    setDirtyPolicies((current) => current[purpose] === dirty ? current : { ...current, [purpose]: dirty })
  }, [])
  // 回调身份固定，避免隐藏用途在父列表刷新时重复报告 dirty。
  const [dirtyCallbacks] = useState(() => Object.fromEntries(CROP_PURPOSES.map(({ purpose }) => [purpose, (dirty: boolean) => setPolicyDirty(purpose, dirty)])) as Record<CropPurpose, (dirty: boolean) => void>)
  const confirmContent = confirmation ? cropConfirmation(confirmation) : null
  const dirtyCount = Object.values(dirtyPolicies).filter(Boolean).length

  return <div className="space-y-8">
    <div inert={confirmation !== null}>
      <section aria-label="裁剪模型" className="space-y-4">
        <header className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-center gap-2">
            <h2 ref={heading} tabIndex={-1} className="text-lg font-semibold text-slate-950">裁剪模型配置</h2>
            <SettingsHint label="裁剪与元数据配置说明">为题目定位、主识别、自动审核和元数据分析选择模型。</SettingsHint>
          </div>
          <div className="flex gap-2">
            <button type="button" disabled={busy} className={cropSecondaryClass} onClick={() => void reload()}>重新读取</button>
            {purposeFilter !== 'all' ? <button type="button" disabled={blocked} className={cropPrimaryClass} onClick={() => openEditor({ config: configs[0], source: null })}>添加配置</button> : null}
          </div>
        </header>
        {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
        {notice ? <p role="status" className={`rounded-lg p-3 text-sm ${stale ? 'bg-amber-50 text-amber-800' : 'bg-emerald-50 text-emerald-800'}`}>{notice}</p> : null}
        {busy ? <p role="status" className="text-sm text-slate-600">{busyLabel}</p> : null}
        <div className="flex flex-wrap items-end gap-3">
          <label className="grid gap-1.5 text-xs font-medium text-slate-600">用途
            <select value={purposeFilter} className={`${cropControlClass} min-w-40`} onChange={(event) => { const next = event.target.value as CropPurpose | 'all'; setPurposeFilter(next); if (next !== 'all') setPolicyPurpose(next); setPage(1) }}>
              <option value="all">全部用途</option>
              {CROP_PURPOSES.map((config) => <option key={config.purpose} value={config.purpose}>{config.title}</option>)}
            </select>
          </label>
          <label className="grid min-w-48 flex-1 gap-1.5 text-xs font-medium text-slate-600">搜索
            <input type="search" value={search} className={`${cropControlClass} w-full`} placeholder="模型、别名或服务商" onChange={(event) => { setSearch(event.target.value); setPage(1) }} />
          </label>
          <div role="group" aria-label="配置状态" className="flex gap-1 rounded-lg bg-slate-100 p-1">
            {(['enabled', 'disabled'] as const).map((value) => <button
              key={value} type="button" aria-pressed={status === value}
              className={`${cropButtonClass} ${status === value ? 'bg-white text-slate-950 shadow-sm' : 'text-slate-500'}`}
              onClick={() => { setStatus(value); setPage(1) }}
            >{value === 'enabled' ? '已启用' : '已停用'} <span className="tabular-nums">{counts[value]}</span></button>)}
          </div>
        </div>
        <CropBindingTable
          configs={configs} entries={entries} purposes={purposes} splitPurpose={splitPurpose} providers={providers}
          status={status} busy={blocked} total={filtered.length}
          onAdd={(config) => openEditor({ config, source: null })}
          onEdit={(config, source) => openEditor({ config, source })}
          onFallback={(config, binding) => { if (!busyRef.current && !stale) setFallbackTarget({ binding, requiresImages: config.requiresImages }) }}
          onAction={(action) => { if (!busyRef.current && !stale) { setError(null); setNotice(null); setConfirmation(action) } }}
        />
        <nav aria-label="配置分页" className="flex flex-wrap items-center justify-between gap-3 text-sm text-slate-500">
          <p aria-live="polite">共 {filtered.length} 个配置{filtered.length > 0 ? ` · 显示 ${(currentPage - 1) * pageSize + 1}–${Math.min(currentPage * pageSize, filtered.length)}` : ''}</p>
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-2 text-xs">每页
              <select value={pageSize} className={cropControlClass} onChange={(event) => { setPageSize(Number(event.target.value)); setPage(1) }}>{CROP_PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}</select>
            </label>
            <button type="button" disabled={currentPage <= 1} className={cropSecondaryClass} onClick={() => setPage(currentPage - 1)}>上一页</button>
            <span className="tabular-nums">{currentPage} / {pages}</span>
            <button type="button" disabled={currentPage >= pages} className={cropSecondaryClass} onClick={() => setPage(currentPage + 1)}>下一页</button>
          </div>
        </nav>
      </section>
      <section aria-label="用途流程设置" className="mt-8 space-y-4 border-t border-slate-200 pt-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <h2 className="text-base font-semibold text-slate-950">流程设置</h2>
            <SettingsHint label="用途流程设置说明">调整各用途的输入长度、生成方式和调用时限。</SettingsHint>
          </div>
          <label className="flex flex-wrap items-center gap-2 text-sm text-slate-600">流程用途
            <select value={policyPurpose} className={cropControlClass} onChange={(event) => setPolicyPurpose(event.target.value as CropPurpose)}>
              {CROP_PURPOSES.map((config) => <option key={config.purpose} value={config.purpose}>{config.title}{dirtyPolicies[config.purpose] ? ' · 未保存' : ''}</option>)}
            </select>
          </label>
        </div>
        {dirtyCount > 0 ? <p role="status" className="text-xs text-amber-800">{dirtyCount} 个用途有未保存修改：{CROP_PURPOSES.filter((config) => dirtyPolicies[config.purpose]).map((config) => config.title).join('、')}</p> : null}
        {CROP_PURPOSES.map((config) => <div key={config.purpose} hidden={policyPurpose !== config.purpose}>
          <ProcessPolicySettings purpose={config.purpose} title={config.title.endsWith('模型') ? config.title : `${config.title}模型`} onDirtyChange={dirtyCallbacks[config.purpose]} />
        </div>)}
      </section>
    </div>
    {editor ? <CropBindingDrawer editor={editor} providers={providers} busy={busy} stale={stale} onReload={() => void reload()} error={error} notice={stale ? notice : null} onClose={closeEditor} onSave={saveDraft} /> : null}
    {confirmation && confirmContent ? <CropBindingConfirmation {...confirmContent} busy={busy} onCancel={() => setConfirmation(null)} onConfirm={confirm} /> : null}
    {fallbackTarget ? <FallbackDialog binding={fallbackTarget.binding} providers={providers} requiresImages={fallbackTarget.requiresImages} onChanged={onRefresh} onClose={() => setFallbackTarget(null)} /> : null}
  </div>
}
