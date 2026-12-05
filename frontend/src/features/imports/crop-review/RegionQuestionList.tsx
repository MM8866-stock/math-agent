// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/RegionQuestionList.tsx）。
/**
 * 模块职责：裁剪校对页的题目列表，含选中、重命名、角色设置与合并/拆分操作。
 */

'use client'

import { useCallback, useEffect, useState } from 'react'
import { getImportRegionPreview, type RegionPartRole, type RegionQuestionV2Dto } from '@/lib/api'
import { REGION_ROLES } from './regionV2Draft'
import { RegionPartMerge } from './RegionPartMerge'
import { errorLabel, questionLabel, ROLE_LABELS } from './regionReviewModel'
import { useRegionAsset, type RegionAssetStatus } from './useRegionAsset'

/** 题目列表上的结构操作：与下一题合并、拆分、删除。 */
export type QuestionAction = 'merge_next' | 'split' | 'delete'

const buttonClass = 'rounded border border-slate-300 bg-white px-2 py-1 text-xs hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40'

/** 本页题目列表：选中、题号、片段类型与常用结构操作；缩略图固定展示服务端保存版本的材料。 */
export function RegionQuestionList({
  jobId, revision, page, questions, saved, hashes, invalid, colors, selectedKey, selectedPartId, readOnly, isLast,
  onSelect, onAction, onRename, onRole, onMerge, onViewed, onAssetStatus,
}: {
  jobId: string
  revision: number
  page: number
  /** 草稿中本页的题目。 */
  questions: RegionQuestionV2Dto[]
  /** 保存版本的同名题目，用于缩略图。 */
  saved: Map<string, RegionQuestionV2Dto>
  hashes: Record<string, string | null>
  invalid: Map<string, string[]>
  colors: Map<string, string>
  selectedKey: string
  selectedPartId: string
  readOnly: boolean
  isLast: (key: string) => boolean
  onSelect: (key: string, partId?: string) => void
  onAction: (action: QuestionAction, key: string) => void
  onRename: (key: string, value: string) => void
  onRole: (key: string, partId: string, role: RegionPartRole) => void
  onMerge: (key: string, partIds: string[], role: RegionPartRole) => void
  onViewed: (key: string, hash: string, partId: string) => void
  onAssetStatus?: (key: string, status: RegionAssetStatus) => void
}) {
  if (!questions.length) return <p className="rounded-lg border border-dashed p-4 text-sm text-slate-500">本页还没有题框。在左侧原页空白处拖出一个框即可新建题目。</p>
  return <ul className="space-y-2" aria-label={`第 ${page} 页题目`}>
    {questions.map((q) => {
      const active = q.question_key === selectedKey
      const errors = invalid.get(q.question_key) ?? []
      const savedQuestion = saved.get(q.question_key)
      const hash = hashes[q.question_key]
      const part = q.parts.find((item) => item.part_id === selectedPartId) ?? q.parts.find((item) => item.page_no === page)
      const color = colors.get(q.question_key) ?? '#2563eb'
      return <li key={q.question_key} className={`rounded-lg border bg-white ${active ? 'border-blue-500 ring-1 ring-blue-500' : errors.length ? 'border-red-300' : 'border-slate-200'}`}>
        <button type="button" onClick={() => onSelect(q.question_key)} aria-pressed={active}
          className="flex w-full items-center gap-2 px-3 py-2 text-left">
          <span aria-hidden="true" className="size-3 shrink-0 rounded-sm" style={{ backgroundColor: errors.length ? '#dc2626' : color }} />
          <span className="text-sm font-medium">{questionLabel(q)}</span>
          <span className="text-xs text-slate-500">{q.parts.length} 个片段</span>
          {errors.length ? <span className="ml-auto rounded bg-red-50 px-1.5 py-0.5 text-xs text-red-700">待修：{errors.map(errorLabel).join('、')}</span> : null}
        </button>
        {active ? <div className="space-y-2 border-t px-3 py-2">
          <div className="flex flex-wrap items-end gap-2">
            <label className="grid gap-1 text-xs text-slate-600">题号
              <input value={q.question_no ?? ''} maxLength={32} disabled={readOnly} onChange={(event) => onRename(q.question_key, event.target.value)}
                className="w-20 rounded border px-2 py-1 text-sm" />
            </label>
            {part && !part.material_key ? <label className="grid gap-1 text-xs text-slate-600">选中片段类型
              <select value={part.role} disabled={readOnly} onChange={(event) => {
                const role = REGION_ROLES.find((value) => value === event.target.value)
                if (role) onRole(q.question_key, part.part_id, role)
              }} className="rounded border px-2 py-1 text-sm">
                {REGION_ROLES.filter((role) => role !== 'material').map((role) => <option key={role} value={role}>{ROLE_LABELS[role]}</option>)}
              </select>
            </label> : null}
          </div>
          <RegionPartMerge key={`${page}:${revision}:${q.question_key}:${q.parts.length}`} question={q} page={page}
            selectedPartId={selectedPartId} readOnly={readOnly} onFocus={(partId) => onSelect(q.question_key, partId)}
            onMerge={(partIds, role) => onMerge(q.question_key, partIds, role)} />
          <div className="flex flex-wrap gap-1.5">
            <button type="button" className={buttonClass} disabled={readOnly || isLast(q.question_key)} onClick={() => onAction('merge_next', q.question_key)}>与下一题合并</button>
            <button type="button" className={buttonClass} disabled={readOnly || !part || Boolean(part.material_key)} onClick={() => onAction('split', q.question_key)}>拆成两题</button>
            <button type="button" className={`${buttonClass} text-red-700`} disabled={readOnly} onClick={() => onAction('delete', q.question_key)}>删除此题</button>
          </div>
        </div> : null}
        <div className="border-t px-3 py-2">
          {!savedQuestion || !hash ? <p className="text-xs text-amber-800">{errors.length ? '修好后保存，才会生成裁剪预览。' : '尚无裁剪预览，请先保存。'}</p>
            : <div className="space-y-1">
              {savedQuestion.parts.map((item, index) => <Thumb key={item.part_id} jobId={jobId} revision={revision} questionKey={q.question_key}
                partId={item.part_id} index={index} hash={hash} label={`${questionLabel(q)} 裁剪预览 ${item.part_id}`} onViewed={onViewed} onAssetStatus={onAssetStatus} />)}
            </div>}
        </div>
      </li>
    })}
  </ul>
}

function Thumb({ jobId, revision, questionKey, partId, index, hash, label, onViewed, onAssetStatus }: {
  jobId: string; revision: number; questionKey: string; partId: string; index: number; hash: string; label: string
  onViewed: (key: string, hash: string, partId: string) => void
  onAssetStatus?: (key: string, status: RegionAssetStatus) => void
}) {
  // 草稿材料包的片段不带 part_id，按保存版本片段序号取预览；hash 与 revision 仍由服务端校验。
  const assetKey = `thumb:${jobId}:${revision}:${hash}:${questionKey}:${partId}`
  const load = useCallback((signal: AbortSignal) => getImportRegionPreview(jobId, questionKey, index, hash, revision, signal), [jobId, questionKey, index, hash, revision])
  const asset = useRegionAsset(`${jobId}:${revision}:${hash}:${questionKey}:${index}`, load)
  const [failed, setFailed] = useState('')
  const hasError = Boolean(asset.error) || (failed === asset.url && Boolean(asset.url))

  useEffect(() => {
    if (!onAssetStatus) return
    if (hasError) onAssetStatus(assetKey, 'error')
    else if (asset.url) onAssetStatus(assetKey, 'ready')
  }, [asset.url, assetKey, hasError, onAssetStatus])

  if (hasError) return <div role="alert" className="flex items-center gap-2 text-xs text-red-700">
    预览加载失败{asset.error ? `：${asset.error}` : ''}
    <button type="button" onClick={() => { setFailed(''); asset.retry() }} className="rounded border px-2 py-0.5">重试</button>
  </div>
  if (!asset.url) return <p role="status" className="text-xs text-slate-400">正在加载预览…</p>
  // 已认证 blob URL，不能交给 next/image 做优化。
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={asset.url} alt={label} className="h-auto w-full rounded border border-slate-100" onLoad={(event) => {
    if (event.currentTarget.naturalWidth > 0 && event.currentTarget.naturalHeight > 0) onViewed(questionKey, hash, partId)
    else setFailed(asset.url)
  }} onError={() => setFailed(asset.url)} />
}
