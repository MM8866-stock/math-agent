// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/RegionPartMerge.tsx）。
/**
 * 模块职责：把本页多个独占片段合并为一个片段，并选择合并后的角色。
 */

'use client'

import { useState } from 'react'
import type { RegionPartRole, RegionQuestionV2Dto } from '@/lib/api'
import { mergeablePageParts, REGION_ROLES } from './regionV2Draft'
import { ROLE_LABELS } from './regionReviewModel'

type RegionPartMergeProps = {
  question: RegionQuestionV2Dto
  page: number
  selectedPartId: string
  readOnly: boolean
  onFocus: (partId: string) => void
  onMerge: (partIds: string[], role: RegionPartRole) => void
}

/** 只选择本页独占片段；父级在页码、修订或片段变化时用 key 重置选择。 */
export function RegionPartMerge({ question, page, selectedPartId, readOnly, onFocus, onMerge }: RegionPartMergeProps) {
  const [checked, setChecked] = useState<string[]>([])
  const [chosenRole, setChosenRole] = useState<RegionPartRole | ''>('')
  const eligible = mergeablePageParts(question, page)
  const eligibleIds = new Set(eligible.map((part) => part.part_id))
  const targets = eligible.filter((part) => checked.includes(part.part_id))
  const sameRole = targets.length > 0 && targets.every((part) => part.role === targets[0]?.role)
  const role = chosenRole || (sameRole ? targets[0]?.role ?? '' : '')
  const localParts = question.parts.map((part, index) => ({ part, number: index + 1 })).filter(({ part }) => part.page_no === page)

  return <fieldset disabled={readOnly} className="space-y-2 rounded border border-slate-200 bg-slate-50 p-2 text-xs">
    <legend className="px-1 font-medium text-slate-800">合并片段</legend>
    <p className="text-slate-600">勾选本页要合并的片段；点“定位”查看左侧对应框。</p>
    <ul className="max-h-48 space-y-1 overflow-auto" aria-label="本页可选片段">
      {localParts.map(({ part, number }) => {
        const allowed = eligibleIds.has(part.part_id)
        return <li key={part.part_id} className={`flex items-center gap-2 rounded p-1 ${selectedPartId === part.part_id ? 'bg-blue-100' : 'bg-white'}`}>
          <label className="flex min-w-0 flex-1 items-center gap-2">
            <input type="checkbox" checked={checked.includes(part.part_id)} disabled={readOnly || !allowed} onChange={(event) => {
              const isChecked = event.target.checked
              setChecked((previous) => isChecked ? [...previous, part.part_id] : previous.filter((id) => id !== part.part_id))
              setChosenRole('')
              onFocus(part.part_id)
            }} />
            <span>片段 {number} · {ROLE_LABELS[part.role]}{allowed ? '' : '（共享，不可合并）'}</span>
          </label>
          <button type="button" aria-label={`定位片段 ${number}`} aria-pressed={selectedPartId === part.part_id}
            onClick={() => onFocus(part.part_id)} className="shrink-0 rounded border px-2 py-0.5 text-blue-700 disabled:opacity-40">定位</button>
        </li>
      })}
    </ul>
    {eligible.length < 2 ? <p className="text-amber-800">本页不足两个非共享片段，不能合并；跨页片段需分别处理。</p> : null}
    <div className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1 text-slate-600">合并后类型
        <select value={role} disabled={readOnly || targets.length < 2} onChange={(event) => {
          setChosenRole(REGION_ROLES.find((value) => value === event.target.value && value !== 'material') ?? '')
        }} className="rounded border bg-white px-2 py-1 text-sm">
          <option value="">请选择类型</option>
          {REGION_ROLES.filter((value) => value !== 'material').map((value) => <option key={value} value={value}>{ROLE_LABELS[value]}</option>)}
        </select>
      </label>
      <button type="button" disabled={readOnly || targets.length < 2 || !role}
        onClick={() => { if (targets.length >= 2 && role) onMerge(targets.map((part) => part.part_id), role) }}
        className="rounded bg-blue-700 px-3 py-1.5 text-white disabled:cursor-not-allowed disabled:opacity-40">合并选中 {targets.length} 个片段</button>
    </div>
    {targets.length > 1 && !sameRole ? <p className="text-amber-800">所选片段类型不同，请明确选择合并后类型；答案、解析的关联状态会随之更新。</p> : null}
    <p className="text-slate-500">合并框会覆盖所选片段及中间区域，请勿夹入其他题。可撤销，保存后再核对裁剪预览。</p>
  </fieldset>
}
