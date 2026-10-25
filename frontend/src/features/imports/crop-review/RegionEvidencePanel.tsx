// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/RegionEvidencePanel.tsx）。
/**
 * 模块职责：区域证据面板，展示原页与解析块、诊断，并支持块级覆盖编辑与逐页确认。
 */

'use client'

import { useCallback, useEffect, useState } from 'react'
import type { CSSProperties, ReactNode } from 'react'
import { getImportPagePreview, type RegionBlockDto, type RegionBlockOverrideDto, type RegionDetailV2Dto, type RegionDiagnosticDto, type RegionManifestV2Dto } from '@/lib/api'
import { RegionRectFields } from './RegionRectFields'
import { upsertBlockOverride } from './regionV2Draft'
import { useRegionAsset, type RegionAssetStatus } from './useRegionAsset'

const BLOCK_ROLES = ['question_start', 'question_body', 'option', 'subquestion', 'figure', 'table', 'answer', 'solution', 'material', 'structure', 'page_furniture', 'unknown']

/** 渲染块列表与诊断/覆盖编辑区；embedded 模式下不再重复显示原页。 */
export function RegionEvidencePanel({ detail, draft, page, readOnly, reviewDisabled, reviewed, onReviewed, onAssetStatus, onChange, focusBlockId, onLocate, embedded = false }: {
  /** 嵌在高级区时原页已由主画布展示，这里只保留块列表与块覆盖编辑。 */
  embedded?: boolean
  detail: RegionDetailV2Dto
  draft: RegionManifestV2Dto
  page: number
  readOnly: boolean
  reviewDisabled: boolean
  reviewed: boolean
  onReviewed: (page: number, checked: boolean) => void
  onAssetStatus: (key: string, status: RegionAssetStatus) => void
  onChange: (draft: RegionManifestV2Dto) => void
  /** 点击诊断定位后要标出的块；空串表示当前没有定位目标。 */
  focusBlockId: string
  onLocate: (blockId: string, pageNo: number) => void
}) {
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [blockId, setBlockId] = useState('')
  const [locatedFocus, setLocatedFocus] = useState('')
  const hardIds = new Set([...detail.hard_errors, ...detail.diagnostics.filter((issue) => issue.severity === 'error')].map((issue) => issue.block_id))
  const matchesFilter = (block: RegionBlockDto, targetPage: number) => {
    if (block.page_no !== targetPage) return false
    const owner = blockOwnership(draft, block.id)
    if (filter === 'hard' && !hardIds.has(block.id)) return false
    if (filter !== 'all' && filter !== 'hard' && owner.kind !== filter) return false
    return `${block.id} ${block.text ?? ''} ${block.kind}`.toLowerCase().includes(query.trim().toLowerCase())
  }
  const blocks = detail.blocks.filter((block) => matchesFilter(block, page))
  const selected = blocks.find((block) => block.id === blockId) ?? blocks[0]
  // 定位目标被当前搜索或筛选隐藏时，先清空搜索并回到“全部”，否则标出的块在列表里不可见；只改视图条件，不写草稿也不确认。
  const revealLocated = (targetBlockId: string, targetPage: number) => {
    const target = detail.blocks.find((block) => block.id === targetBlockId)
    if (!target || matchesFilter(target, targetPage)) return
    setQuery('')
    setFilter('all')
  }
  const locate = (targetBlockId: string, targetPage: number) => {
    setLocatedFocus(targetBlockId)
    revealLocated(targetBlockId, targetPage)
    onLocate(targetBlockId, targetPage)
  }
  if (focusBlockId && focusBlockId !== locatedFocus) {
    // 面板外的“定位到原页”（服务端校验区）只更新 focusBlockId，这里做同样的放开。
    setLocatedFocus(focusBlockId)
    revealLocated(focusBlockId, page)
  }
  const overlay = <>
    {draft.questions.flatMap((question) => question.parts.filter((part) => part.page_no === page).map((part) => (
      <div key={`${question.question_key}:${part.part_id}`} aria-hidden="true" className="pointer-events-none absolute border-2 border-blue-600 bg-blue-500/5" style={rectStyle(part.rect)}>
        <span className="absolute left-0 top-0 bg-blue-700 px-1 text-[10px] text-white">{question.question_key} · {part.role}</span>
      </div>
    )))}
    {blocks.map((block) => <button key={block.id} type="button" aria-label={`查看证据块 ${block.id}`} aria-pressed={selected?.id === block.id}
      onClick={() => setBlockId(block.id)} style={rectStyle(block.rect)}
      className={`absolute border border-dashed ${hardIds.has(block.id) ? 'border-red-600 bg-red-500/10' : 'border-amber-600'} ${selected?.id === block.id ? 'ring-2 ring-amber-500' : ''}`} />)}
  </>
  return <section className="min-w-0 space-y-4 rounded-xl border border-slate-200 bg-white p-4" aria-label="原页与块证据">
    <h2 className="font-semibold">原页与块证据 · 第 {page} 页</h2>
    <p className="text-xs text-slate-500">蓝框为当前草稿，橙色虚框为不可改写的原始证据；覆盖只记录人工修订，保存后以服务器重算为准。</p>
    {embedded ? null : <OriginalPage key={`${detail.revision}:${page}`} jobId={detail.job_id} page={page} revision={detail.revision}
      declaredAspect={pageAspect(detail, page)} overlay={overlay} reviewed={reviewed} reviewDisabled={reviewDisabled}
      onReviewed={onReviewed} onStatus={onAssetStatus} />}
    <div className="grid grid-cols-2 gap-3">
      <label className="text-xs text-slate-600">块筛选
        <select aria-label="块筛选" value={filter} onChange={(event) => setFilter(event.target.value)} className="mt-1 w-full rounded border p-2">
          <option value="all">全部块</option><option value="hard">硬错误块</option><option value="question">题目引用</option>
          <option value="shared_material">共享材料</option><option value="excluded">人工排除</option><option value="unresolved">未引用 / 待处置</option>
        </select>
      </label>
      <label className="text-xs text-slate-600">搜索块证据
        <input value={query} onChange={(event) => setQuery(event.target.value)} className="mt-1 w-full rounded border p-2" />
      </label>
    </div>
    <div className="max-h-52 space-y-1 overflow-auto" aria-label="证据块列表">
      {blocks.map((block) => <button key={block.id} type="button" onClick={() => setBlockId(block.id)} aria-pressed={selected?.id === block.id}
        aria-current={block.id === focusBlockId ? 'true' : undefined}
        className={`w-full rounded border p-2 text-left text-xs ${selected?.id === block.id ? 'border-blue-500 bg-blue-50' : 'border-slate-200'} ${block.id === focusBlockId ? 'ring-2 ring-red-500' : ''}`}>
        <strong>{block.id}</strong> · {block.kind} · {blockOwnership(draft, block.id).label}{hardIds.has(block.id) ? ' · 硬错误' : ''}
        {block.id === focusBlockId ? <span className="ml-1 rounded bg-red-100 px-1 text-red-700">诊断定位</span> : null}
      </button>)}
      {!blocks.length ? <p className="text-xs text-slate-500">本页没有匹配的块证据。</p> : null}
    </div>
    {selected ? <BlockEditor key={`${page}:${selected.id}`} block={selected} draft={draft} readOnly={readOnly} onChange={onChange} /> : null}
    <ul className="space-y-1 text-xs">
      {detail.diagnostics.filter((issue) => issue.page_no === page).map((issue, index) => {
        const target = locateTarget(issue, detail.page_count)
        const label = `${issue.severity} · ${issue.block_id || '无块 ID'} · ${issue.code} · ${(issue.question_keys ?? []).join('、')}`
        return <li key={issue.token ?? `${issue.block_id}:${index}`} className={issue.severity === 'error' ? 'text-red-700' : 'text-amber-800'}>
          {target
            ? <button type="button" className="underline" onClick={() => locate(target.blockId, target.page)}>{label} · 第 {target.page} 页 · 定位到原页</button>
            : <span>{label} · 缺少可定位页码或块 ID，无法定位到原页</span>}
        </li>
      })}
    </ul>
    <details className="text-xs text-slate-600"><summary className="cursor-pointer">本页片段追溯（只读）</summary>
      <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(detail.part_evidence.filter((item) => item.page_no === page), null, 2)}</pre>
    </details>
  </section>
}

function OriginalPage({ jobId, page, revision, declaredAspect, overlay, reviewed, reviewDisabled, onReviewed, onStatus }: {
  jobId: string; page: number; revision: number; declaredAspect: number; overlay: ReactNode; reviewed: boolean; reviewDisabled: boolean
  onReviewed: (page: number, checked: boolean) => void
  onStatus: (key: string, status: RegionAssetStatus) => void
}) {
  const load = useCallback((signal: AbortSignal) => getImportPagePreview(jobId, page, signal), [jobId, page])
  const asset = useRegionAsset(`${jobId}:${revision}:page:${page}`, load)
  const [decoded, setDecoded] = useState('')
  const [aspect, setAspect] = useState(declaredAspect)
  const status: RegionAssetStatus = asset.error ? 'error' : asset.url && decoded === asset.url ? 'ready' : 'loading'
  useEffect(() => { onStatus(`page:${page}`, status) }, [onStatus, page, status])
  return <>
    <div className="relative w-full overflow-hidden border border-slate-300 bg-slate-50" style={{ aspectRatio: String(aspect) }}>
      {asset.error ? <div role="alert" className="absolute inset-0 flex flex-col items-center justify-center gap-2 p-4 text-center text-sm text-red-700">
        <p>第 {page} 页原页加载失败：{asset.error}</p>
        <button type="button" onClick={asset.retry} className="rounded border border-red-300 px-3 py-1">重试原页</button>
      </div> : asset.url ? <>
        {/* eslint-disable-next-line @next/next/no-img-element -- 原页预览是鉴权接口返回的 blob URL，无法交给图片优化器。 */}
        <img src={asset.url} alt={`第 ${page} 页原页`} className="absolute inset-0 size-full object-contain" draggable={false}
          onLoad={(event) => {
            const image = event.currentTarget
            if (image.naturalWidth > 0 && image.naturalHeight > 0) {
              setDecoded(asset.url)
              setAspect(image.naturalWidth / image.naturalHeight)
            } else asset.fail('原页图像无法显示，请重试。')
          }} onError={() => asset.fail('原页图像无法显示，请重试。')} />
        {overlay}
      </> : <p role="status" className="absolute inset-0 flex items-center justify-center text-sm text-slate-500">正在加载第 {page} 页原页…</p>}
    </div>
    <label className="flex items-start gap-2 text-sm">
      <input type="checkbox" checked={reviewed} disabled={reviewDisabled || status !== 'ready'} onChange={(event) => onReviewed(page, event.target.checked)} />
      已核对第 {page} 页原件与覆盖
    </label>
  </>
}

function BlockEditor({ block, draft, readOnly, onChange }: {
  block: RegionBlockDto; draft: RegionManifestV2Dto; readOnly: boolean; onChange: (draft: RegionManifestV2Dto) => void
}) {
  const override = draft.block_overrides.find((item) => item.block_id === block.id)
  const update = (patch: Partial<RegionBlockOverrideDto>) => onChange(upsertBlockOverride(draft, { block_id: block.id, ...patch }))
  const ownerValue = override?.owner_type ? `${override.owner_type}${override.owner_key ? `:${override.owner_key}` : ''}` : ''
  return <div className="space-y-3 rounded-lg bg-slate-50 p-3">
    <h3 className="text-sm font-semibold">块 {block.id} · 原始 OCR（只读）</h3>
    <pre className="max-h-44 overflow-auto whitespace-pre-wrap break-words text-xs">{block.text || '无 OCR 文本'}</pre>
    <p className="text-xs text-slate-500">原范围 {block.rect.join(' / ')} · 阅读序 {block.reading_order ?? '未提供'} · 当前归属：{blockOwnership(draft, block.id).label}</p>
    <fieldset disabled={readOnly || block.label_input === false} className="space-y-3">
      <legend className="text-xs font-semibold">人工块覆盖（不修改原始证据）</legend>
      <RegionRectFields rect={override?.rect ?? block.rect} label={`块 ${block.id}`} onChange={(rect) => update({ rect })} />
      <label className="grid gap-1 text-xs">块归属
        <select aria-label={`块 ${block.id} 归属`} value={ownerValue} onChange={(event) => {
          const [owner, key] = event.target.value.split(':')
          if (!owner) {
            const rest = { ...override, block_id: block.id }
            delete rest.owner_type; delete rest.owner_key
            onChange({ ...draft, block_overrides: draft.block_overrides.map((item) => item.block_id === block.id ? rest : item) })
          } else if (owner === 'question' || owner === 'shared_material' || owner === 'excluded' || owner === 'unresolved') {
            update({ owner_type: owner, owner_key: key ?? null, suppressed: false, ...(owner === 'excluded' ? { role: 'page_furniture' } : {}) })
          }
        }} className="rounded border p-2">
          <option value="">保留原标签归属</option>
          {draft.questions.map((q) => <option key={q.question_key} value={`question:${q.question_key}`}>题目 {q.question_key}</option>)}
          {draft.shared_materials.map((m) => <option key={m.material_key} value={`shared_material:${m.material_key}`}>共享 {m.material_key}</option>)}
          <option value="excluded">排除</option><option value="unresolved">待处置</option>
        </select>
      </label>
      <label className="grid gap-1 text-xs">块角色
        <select aria-label={`块 ${block.id} 角色`} value={override?.role ?? ''} onChange={(event) => {
          if (event.target.value) update({ role: event.target.value })
          else {
            const rest = { ...override, block_id: block.id }; delete rest.role
            onChange({ ...draft, block_overrides: draft.block_overrides.map((item) => item.block_id === block.id ? rest : item) })
          }
        }} className="rounded border p-2"><option value="">保留原标签角色</option>{BLOCK_ROLES.map((role) => <option key={role} value={role}>{role}</option>)}</select>
      </label>
      <label className="flex gap-2 text-xs"><input type="checkbox" checked={override?.suppressed === true} onChange={(event) => update({ suppressed: event.target.checked })} />排除块 {block.id}</label>
      <label className="grid gap-1 text-xs">块覆盖理由{override?.owner_type === 'excluded' || override?.suppressed ? '（排除时必须填写）' : '（可选）'}
        <input aria-label={`块 ${block.id} 覆盖理由`} maxLength={80} value={override?.reason ?? ''} placeholder="可补充覆盖或排除理由" onChange={(event) => update({ reason: event.target.value })} className="rounded border p-2" />
      </label>
      <button type="button" disabled={!override} onClick={() => onChange({ ...draft, block_overrides: draft.block_overrides.filter((item) => item.block_id !== block.id) })} className="rounded border px-3 py-1 text-xs disabled:opacity-40">移除本块人工覆盖</button>
    </fieldset>
  </div>
}

function blockOwnership(draft: RegionManifestV2Dto, id: string): { kind: string; label: string } {
  const override = draft.block_overrides.find((item) => item.block_id === id)
  if (override?.suppressed || override?.owner_type === 'excluded') return { kind: 'excluded', label: '人工排除' }
  if (override?.owner_type) return { kind: override.owner_type, label: `${override.owner_type} ${override.owner_key ?? ''}` }
  const material = draft.shared_materials.find((m) => m.parts.some((p) => p.block_ids.includes(id) || p.replaces_block_ids?.includes(id)))
  if (material) return { kind: 'shared_material', label: `共享 ${material.material_key}` }
  const questions = draft.questions.filter((q) => q.parts.some((p) => p.block_ids.includes(id) || p.replaces_block_ids?.includes(id)))
  return questions.length ? { kind: 'question', label: questions.map((q) => q.question_key).join('、') } : { kind: 'unresolved', label: '未引用 / 原标签未提供' }
}
function rectStyle(rect: readonly number[]): CSSProperties {
  const [x0, y0, x1, y1] = rect
  if (x0 === undefined || y0 === undefined || x1 === undefined || y1 === undefined || x1 <= x0 || y1 <= y0) return { display: 'none' }
  return { left: `${x0 / 10}%`, top: `${y0 / 10}%`, width: `${(x1 - x0) / 10}%`, height: `${(y1 - y0) / 10}%` }
}
function pageAspect(detail: RegionDetailV2Dto, page: number): number {
  const size = detail.pages.find((item) => item.page_no === page)
  return size?.width && size?.height && size.width > 0 && size.height > 0 ? size.width / size.height : 3 / 4
}

function locateTarget(issue: RegionDiagnosticDto, pageCount: number): { blockId: string; page: number } | null {
  const { block_id: blockId, page_no: pageNo } = issue
  if (!blockId || typeof pageNo !== 'number' || !Number.isInteger(pageNo) || pageNo < 1 || pageNo > pageCount) return null
  return { blockId, page: pageNo }
}
