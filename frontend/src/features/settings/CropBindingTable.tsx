'use client'

import type { ModelBindingDto, ModelBindingPurposeDto, ModelProviderDto } from '@/lib/api'

import { SettingsHint } from './SettingsHint'
import {
  cropBindings, cropButtonClass, cropModelInfo, cropPurposeNote, isCropBindingEnabled, isFallbackAvailable, isRecognitionPurpose,
  type CropBindingAction, type CropBindingEntry, type CropBindingStatus, type CropPurposeConfig,
} from './cropModelSettings'
import styles from './CropModelSettings.module.css'

interface CropBindingTableProps {
  configs: readonly CropPurposeConfig[]
  entries: CropBindingEntry[]
  purposes: ModelBindingPurposeDto[]
  splitPurpose: ModelBindingPurposeDto | null
  providers: ModelProviderDto[]
  status: CropBindingStatus
  busy: boolean
  total: number
  onAdd: (config: CropPurposeConfig) => void
  onEdit: (config: CropPurposeConfig, binding: ModelBindingDto) => void
  onFallback?: (config: CropPurposeConfig, binding: ModelBindingDto) => void
  onAction: (action: CropBindingAction) => void
}

/** 同一张表按用途分组；用途来源提示不受绑定状态筛选和分页影响。 */
export function CropBindingTable({ configs, entries, purposes, splitPurpose, providers, status, busy, total, onAdd, onEdit, onFallback, onAction }: CropBindingTableProps) {
  return <div className="rounded-xl border border-slate-200 bg-white">
    <div className="overflow-x-auto">
      <table className="w-full min-w-[820px] table-fixed border-collapse text-left text-sm">
        <caption className="sr-only">裁剪与元数据模型配置，按用途分组</caption>
        <colgroup><col className="w-[17%]" /><col className="w-[26%]" /><col className="w-[15%]" /><col className="w-[13%]" /><col className="w-[29%]" /></colgroup>
        <thead className="bg-slate-50 text-xs text-slate-500">
          <tr>{['用途', '模型', '服务商', '状态', '操作'].map((label) => <th scope="col" key={label} className="px-4 py-3 font-medium">{label}</th>)}</tr>
        </thead>
        {total === 0 ? <tbody><tr><td colSpan={5} className="border-t border-slate-200 px-4 py-5 text-center text-slate-500">没有符合筛选条件的{status === 'enabled' ? '已启用' : '已停用'}配置。</td></tr></tbody> : null}
        {configs.map((config, index) => {
          const dto = purposes.find((item) => item.purpose === config.purpose) || null
          const activeBinding = dto?.active
          const rows = entries.filter((entry) => entry.config.purpose === config.purpose)
          const note = cropPurposeNote(config, dto, purposes, splitPurpose, providers)
          const bindings = cropBindings(dto)
          if (rows.length === 0 && !note && bindings.length > 0) return null
          return <tbody key={config.purpose} aria-label={`${config.title.endsWith('模型') ? config.title : `${config.title}模型`}配置`}>
            <tr className="border-t border-slate-200 bg-slate-50/70">
              <th scope="rowgroup" colSpan={5} className="px-4 py-2.5 font-normal">
                <div className="flex items-start justify-between gap-4">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-slate-800">{config.title}</span>
                      <SettingsHint label={`${config.title}用途说明`}>{config.description}</SettingsHint>
                      {bindings.length === 0 ? <span className="text-xs text-slate-500">尚未添加配置</span> : null}
                    </div>
                    {note ? <p className={`mt-1 break-words text-xs leading-5 ${note.warning ? 'text-amber-800' : 'text-slate-600'}`}>{note.message}</p> : null}
                  </div>
                  <div className="flex shrink-0 flex-wrap justify-end gap-1">
                    {isRecognitionPurpose(config.purpose) && activeBinding ? <button type="button" disabled={busy} className={`${cropButtonClass} text-slate-700`} onClick={() => onAction({ kind: 'inherit', config, binding: activeBinding, isCurrent: true })}>恢复继承</button> : null}
                    <button type="button" disabled={busy} className={`${cropButtonClass} text-blue-700`} aria-label={`添加${config.title}配置`} onClick={() => onAdd(config)}>＋ 添加配置</button>
                  </div>
                </div>
              </th>
            </tr>
            {rows.map(({ binding }) => <CropBindingRow
              key={binding.id}
              config={config}
              binding={binding}
              dto={dto}
              providers={providers}
              busy={busy}
              delay={Math.min(index, 5) * 24}
              onEdit={() => onEdit(config, binding)}
              onFallback={onFallback ? () => onFallback(config, binding) : undefined}
              onAction={onAction}
            />)}
          </tbody>
        })}
      </table>
    </div>
  </div>
}

function CropBindingRow({ config, binding, dto, providers, busy, delay, onEdit, onFallback, onAction }: {
  config: CropPurposeConfig
  binding: ModelBindingDto
  dto: ModelBindingPurposeDto | null
  providers: ModelProviderDto[]
  busy: boolean
  delay: number
  onEdit: () => void
  onFallback?: () => void
  onAction: (action: CropBindingAction) => void
}) {
  const enabled = isCropBindingEnabled(binding, dto)
  const current = binding.id === dto?.active?.id
  const info = cropModelInfo(binding, providers)
  const fallbackAvailable = isFallbackAvailable(binding.fallback, providers, Boolean(config.requiresImages))
  const imageBlocked = Boolean(config.requiresImages && !info.imagesOk)
  const testable = binding.status === 'draft' || binding.status === 'failed'
  const activatable = (current && !binding.enabled) || binding.status === 'ready' || binding.status === 'retired'
  const deletable = ['draft', 'ready', 'failed', 'retired', 'active'].includes(binding.status)
  const feedback = binding.status === 'failed' ? '测试失败，请重新测试' : binding.status === 'draft' ? '启用前需测试' : binding.status === 'testing' ? '正在测试…' : null
  const action = (kind: CropBindingAction['kind']) => onAction({ kind, config, binding, isCurrent: current })

  return <tr className={`${styles.row} border-t border-slate-100 align-top hover:bg-slate-50/70`} style={{ animationDelay: `${delay}ms` }}>
    <td className="px-4 py-3 text-slate-600">{config.title}</td>
    <td className="px-4 py-3">
      <p className="break-all font-medium text-slate-900">{info.label}</p>
      {info.label !== binding.model_name ? <p className="mt-1 break-all text-xs text-slate-500">{binding.model_name}</p> : null}
      {binding.fallback ? (
        <p
          title={fallbackAvailable ? `已审批备用：${binding.fallback.provider_name} · ${binding.fallback.model_name}` : '已审批备用模型当前不可用（服务商停用、模型已移除或能力不满足），运行时将跳过'}
          className={`mt-1 inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${fallbackAvailable ? 'bg-indigo-50 text-indigo-700' : 'bg-amber-50 text-amber-800'}`}
        >
          {fallbackAvailable ? `备用：${binding.fallback.model_name}` : `备用不可用：${binding.fallback.model_name}`}
        </p>
      ) : null}
      {imageBlocked ? <p className="mt-1 text-xs text-amber-800">未声明图片能力</p> : null}
      {!config.requiresImages && config.imageWarning && !info.imagesOk ? <div className="mt-1 flex items-center gap-1 text-xs text-slate-500">仅适用于文本题<SettingsHint label="含图题目限制">{config.imageWarning}</SettingsHint></div> : null}
    </td>
    <td className="px-4 py-3 text-slate-600">
      <p className="break-all">{info.providerName}</p>
      {info.issue ? <p className="mt-1 text-xs text-amber-800">{info.issue}</p> : null}
    </td>
    <td className="px-4 py-3">
      <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ${enabled ? 'bg-emerald-50 text-emerald-800' : 'bg-slate-100 text-slate-600'}`}>
        <span aria-hidden="true" className={`size-1.5 rounded-full ${enabled ? 'bg-emerald-500' : 'bg-slate-400'}`} />
        {enabled ? '已启用' : '已停用'}
      </span>
      {feedback ? <p className={`mt-1 text-xs leading-5 ${binding.status === 'failed' ? 'text-red-700' : 'text-slate-500'}`}>{feedback}</p> : null}
    </td>
    <td className="px-3 py-2">
      <div className="flex flex-wrap items-center gap-1">
        {enabled ? <button type="button" disabled={busy} className={`${cropButtonClass} text-amber-800`} onClick={() => action('deactivate')}>停用</button> : <button
          type="button" disabled={busy || !activatable || imageBlocked || !info.providerOk}
          className={`${cropButtonClass} text-blue-700`}
          onClick={() => action(current ? 'reactivate' : 'activate')}
        >启用</button>}
        {testable ? <button type="button" disabled={busy || imageBlocked || !info.providerOk} className={`${cropButtonClass} text-slate-700`} onClick={() => action('test')}>{binding.status === 'failed' ? '重新测试' : '测试'}</button> : null}
        <button type="button" disabled={busy} className={`${cropButtonClass} text-slate-700`} onClick={onEdit}>编辑</button>
        <details className="min-w-0 open:basis-full">
          <summary className={`${cropButtonClass} w-fit cursor-pointer list-none text-slate-500`}>更多 <span aria-hidden="true">⌄</span></summary>
          <div className="mt-1 space-y-2 rounded-lg border border-slate-200 bg-white p-3">
            {onFallback ? <button type="button" disabled={busy} onClick={onFallback} className={`${cropButtonClass} text-slate-700`}>备用模型</button> : null}
            {deletable ? <button type="button" disabled={busy} onClick={() => action('delete')} className={`${cropButtonClass} text-red-700 hover:bg-red-50 active:bg-red-100`}>删除配置</button> : null}
            <details className="text-xs text-slate-500">
              <summary className="cursor-pointer rounded py-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600">技术信息</summary>
              <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-2">
                <dt>版本</dt><dd>{binding.config_version}</dd>
                <dt>配置 ID</dt><dd className="break-all">{binding.id}</dd>
                <dt>服务商 ID</dt><dd className="break-all">{binding.provider_id}</dd>
              </dl>
            </details>
          </div>
        </details>
      </div>
    </td>
  </tr>
}
