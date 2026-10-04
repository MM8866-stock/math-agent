// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/RegionManifestEditor.tsx）。
/**
 * 模块职责：区域清单编辑器，支持题目与片段的增删改、顺序调整与角色设置。
 */

'use client'

import { useState } from 'react'
import type { RegionBlockDto, RegionManifestV2Dto, RegionPartV2Dto, RegionQuestionV2Dto } from '@/lib/api'
import { RegionRectFields } from './RegionRectFields'
import {
  addManualPart, addQuestion, addSharedMaterial, deletePart, deleteQuestion, LINK_STATUSES,
  mergeQuestion, movePart, REGION_ROLES, setQuestionStatus, setSharedReferences,
  splitQuestion, updateQuestionPart, updateSharedPart, type PartPatch,
  deleteSharedPart, moveSharedPart,
} from './regionV2Draft'

const roleLabels = { question: '题干', continuation: '续段', figure: '配图', table: '表格', answer: '答案', solution: '解析', material: '共享材料' }
const statusLabels = { linked: '已关联', source_absent: '原件无此内容', not_selected: '本轮不选择', unresolved: '未解决' }
const buttonClass = 'rounded border border-slate-300 px-2 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-40'

/** 渲染题目与片段编辑表单，所有修改都通过 onChange 回传新草稿。 */
export function RegionManifestEditor({ draft, blocks, page, pageCount, readOnly, selectedKey, onSelect, onChange, onError }: {
  draft: RegionManifestV2Dto; blocks: RegionBlockDto[]; page: number; pageCount: number; readOnly: boolean
  selectedKey: string; onSelect: (key: string) => void; onChange: (draft: RegionManifestV2Dto) => void; onError: (message: string) => void
}) {
  const [partId, setPartId] = useState('')
  const [reason, setReason] = useState('')
  const question = draft.questions.find((q) => q.question_key === selectedKey) ?? draft.questions[0]
  const index = question ? draft.questions.indexOf(question) : -1
  const part = question?.parts.find((p) => p.part_id === partId) ?? question?.parts[0]
  const partIndex = part && question ? question.parts.indexOf(part) : -1
  // 草稿操作可能因校验失败抛错，这里统一转成错误提示，避免中断整个编辑流程。
  const act = (operation: () => RegionManifestV2Dto) => {
    if (readOnly) return
    try { onChange(operation()) } catch (error) { onError(error instanceof Error ? error.message : '无法应用此修改。') }
  }
  const updateQuestion = (patch: Partial<Pick<RegionQuestionV2Dto, 'question_no' | 'section_key'>>) => {
    if (!question) return
    onChange({ ...draft, questions: draft.questions.map((q) => q.question_key === question.question_key ? { ...q, ...patch } : q) })
  }
  const moveQuestion = (direction: -1 | 1) => {
    const target = index + direction
    const other = draft.questions[target]
    if (!question || !other) return
    const questions = [...draft.questions]
    questions[index] = other; questions[target] = question
    onChange({ ...draft, questions: questions.map((q, order) => ({ ...q, source_order: order + 1 })) })
  }
  return <section className="min-w-0 space-y-4 rounded-xl border border-slate-200 bg-white p-4" aria-label="区域清单编辑">
    <h2 className="font-semibold">题目与片段</h2>
    <label className="grid gap-1 text-sm">选择题目
      <select value={question?.question_key ?? ''} onChange={(event) => onSelect(event.target.value)} className="rounded border p-2">
        {!question ? <option value="">暂无题目</option> : null}
        {draft.questions.map((q, offset) => <option key={q.question_key} value={q.question_key}>{offset + 1}. {q.question_key} · 题号 {q.question_no ?? '未填'}</option>)}
      </select>
    </label>
    <fieldset disabled={readOnly} className="space-y-3">
      <legend className="sr-only">编辑题目</legend>
      <button type="button" className={buttonClass} disabled={draft.questions.length >= 80} onClick={() => {
        const next = addQuestion(draft); onChange(next)
        const added = next.questions.at(-1); if (added) onSelect(added.question_key)
      }}>新建题目</button>
      {question ? <>
        <div className="grid grid-cols-2 gap-3">
          <label className="grid gap-1 text-xs">题号<input value={question.question_no ?? ''} maxLength={32} onChange={(event) => updateQuestion({ question_no: event.target.value || null })} className="rounded border p-2" /></label>
          <label className="grid gap-1 text-xs">分区标识<input value={question.section_key ?? ''} maxLength={24} onChange={(event) => updateQuestion({ section_key: event.target.value || null })} className="rounded border p-2" /></label>
        </div>
        <div className="grid grid-cols-2 gap-3">
          {(['answer_status', 'solution_status'] as const).map((field) => {
            const role = field === 'answer_status' ? 'answer' : 'solution'
            const hasRole = question.parts.some((p) => p.role === role)
            return <label key={field} className="grid gap-1 text-xs">{field === 'answer_status' ? '答案状态' : '解析状态'}
              <select value={question[field]} onChange={(event) => {
                const value = LINK_STATUSES.find((status) => status === event.target.value)
                if (value) act(() => setQuestionStatus(draft, question.question_key, field, value))
              }} className="rounded border p-2">
                {LINK_STATUSES.map((status) => <option key={status} value={status} disabled={(status === 'linked') !== hasRole}>{statusLabels[status]} ({status})</option>)}
              </select>
            </label>
          })}
        </div>
        <p className="text-xs text-slate-500">答案与解析分别保存；要不选已有内容，请先删除对应片段并处置源块。无片段时不能选择 linked。</p>
        <p className="text-xs text-slate-500">服务端 reviewed 标记：{question.reviewed ? '是' : '否'}（只读）。低置信警告可在下方逐条接受，理由可选；硬错误仍须修正。</p>
        <label className="grid gap-1 text-xs">操作理由（可选，留空将自动记录准确操作描述）
          <input maxLength={80} value={reason} onChange={(event) => setReason(event.target.value)} placeholder="可补充当前操作理由" className="rounded border p-2" />
        </label>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={buttonClass} onClick={() => {
            const next = addManualPart(draft, 'question', question.question_key, page); onChange(next)
            const added = next.questions.find((q) => q.question_key === question.question_key)?.parts.at(-1)
            if (added) setPartId(added.part_id)
          }}>手工补框</button>
          <button type="button" className={buttonClass} disabled={!part || Boolean(part.material_key)} onClick={() => part && act(() => splitQuestion(draft, question.question_key, part.part_id, reason))}>拆成两题</button>
          <button type="button" className={buttonClass} disabled={index >= draft.questions.length - 1} onClick={() => act(() => mergeQuestion(draft, question.question_key, reason))}>与下一题合并</button>
          <button type="button" className={buttonClass} disabled={index <= 0} onClick={() => moveQuestion(-1)}>上移题序</button>
          <button type="button" className={buttonClass} disabled={index >= draft.questions.length - 1} onClick={() => moveQuestion(1)}>下移题序</button>
          <button type="button" className={`${buttonClass} text-red-700`} onClick={() => act(() => deleteQuestion(draft, question.question_key, reason))}>删除题目并排除专属原块</button>
        </div>
        <p className="text-xs text-slate-500">单片段按水平中线拆分；多片段将当前片段移为新题。删除仅排除不再被其他题或材料引用的源块，原始证据仍保留。</p>
      </> : null}
    </fieldset>
    {question ? <>
      <label className="grid gap-1 text-sm">选择片段
        <select value={part?.part_id ?? ''} onChange={(event) => setPartId(event.target.value)} className="rounded border p-2">
          {!part ? <option value="">暂无片段，请补框</option> : null}
          {question.parts.map((p, offset) => <option key={p.part_id} value={p.part_id}>{offset + 1}. {p.part_id} · {roleLabels[p.role]} · 第 {p.page_no} 页</option>)}
        </select>
      </label>
      {part ? part.material_key ? <p className="rounded bg-blue-50 p-3 text-xs text-blue-800">引用共享材料 {part.material_key} / {part.shared_part_id}。范围只能在下方 canonical 编辑，修改会同步全部引用题。</p> : <fieldset disabled={readOnly} className="space-y-3 rounded-lg border p-3">
        <legend className="px-1 text-xs">当前片段 {part.part_id}</legend>
        <PartFields part={part} label={`片段 ${part.part_id}`} blocks={blocks} pageCount={pageCount} onChange={(patch) => act(() => updateQuestionPart(draft, question.question_key, part.part_id, patch))} />
        <div className="flex flex-wrap gap-2">
          <button type="button" className={buttonClass} disabled={partIndex <= 0 || Boolean(question.parts[partIndex - 1]?.material_key)} onClick={() => act(() => movePart(draft, question.question_key, part.part_id, -1, reason))}>上移片段</button>
          <button type="button" className={buttonClass} disabled={partIndex >= question.parts.length - 1 || Boolean(question.parts[partIndex + 1]?.material_key)} onClick={() => act(() => movePart(draft, question.question_key, part.part_id, 1, reason))}>下移片段</button>
          <button type="button" className={`${buttonClass} text-red-700`} onClick={() => act(() => deletePart(draft, question.question_key, part.part_id, reason))}>删除片段并排除未引用原块</button>
        </div>
      </fieldset> : null}
    </> : null}
    <fieldset disabled={readOnly} className="space-y-4 border-t border-slate-200 pt-3">
      <legend className="font-semibold">共享材料（单一 canonical）</legend>
      <p className="text-xs text-slate-500">不能复制为各题不同的框。新增手工范围自动记录操作描述，修改后全部引用同步。</p>
      <button type="button" className={buttonClass} disabled={!question} onClick={() => question && act(() => addSharedMaterial(draft, question.question_key, page))}>新建共享材料并引用当前题</button>
      {draft.shared_materials.map((material) => <div key={material.material_key} className="space-y-3 rounded-lg border border-blue-200 p-3">
        <h3 className="text-sm font-semibold">共享材料 {material.material_key}</h3>
        <div className="flex flex-wrap gap-3">
          {draft.questions.map((q) => <label key={q.question_key} className="flex gap-1 text-xs">
            <input type="checkbox" checked={material.question_keys.includes(q.question_key)} onChange={(event) => act(() => setSharedReferences(draft, material.material_key,
              event.target.checked ? [...material.question_keys, q.question_key] : material.question_keys.filter((key) => key !== q.question_key)))} />引用题 {q.question_key}
          </label>)}
        </div>
        {material.parts.map((p, offset) => <div key={p.part_id} className="space-y-2 border-t pt-2">
          <PartFields part={p} label={`共享 ${material.material_key} 片段 ${p.part_id}`} blocks={blocks} pageCount={pageCount} material onChange={(patch) => act(() => updateSharedPart(draft, material.material_key, p.part_id, patch))} />
          <div className="flex flex-wrap gap-2">
            <button type="button" className={buttonClass} disabled={offset === 0} onClick={() => act(() => moveSharedPart(draft, material.material_key, p.part_id, -1, reason))}>上移共享片段 {p.part_id}</button>
            <button type="button" className={buttonClass} disabled={offset === material.parts.length - 1} onClick={() => act(() => moveSharedPart(draft, material.material_key, p.part_id, 1, reason))}>下移共享片段 {p.part_id}</button>
            <button type="button" className={`${buttonClass} text-red-700`} onClick={() => act(() => deleteSharedPart(draft, material.material_key, p.part_id, reason))}>删除共享片段 {p.part_id} 及全部引用</button>
          </div>
        </div>)}
        <button type="button" className={buttonClass} onClick={() => act(() => addManualPart(draft, 'shared_material', material.material_key, page))}>给 {material.material_key} 添加共享补框</button>
        {!material.question_keys.length ? <button type="button" className={`${buttonClass} ml-2 text-red-700`} onClick={() => onChange({ ...draft,
          shared_materials: draft.shared_materials.filter((item) => item.material_key !== material.material_key),
          manual_regions: draft.manual_regions.filter((item) => !(item.owner_type === 'shared_material' && item.owner_key === material.material_key)),
        })}>移除未引用材料 {material.material_key}（原块仍需处置）</button> : null}
      </div>)}
    </fieldset>
    <details className="text-xs"><summary className="cursor-pointer">全清单手工记录与替代块（{draft.manual_regions.length}）</summary>
      <ul className="mt-2 space-y-2">{draft.manual_regions.map((region) => <li key={region.manual_id} className="rounded bg-slate-50 p-2">
        {region.manual_id} → {region.owner_type} {region.owner_key} · {region.role} · 第 {region.page_no} 页<br />
        理由：{region.reason || '未填写'}；替代块：{region.replaces_block_ids?.join('、') || '无'}
      </li>)}</ul>
    </details>
  </section>
}

function PartFields({ part, label, blocks, pageCount, material = false, onChange }: {
  part: RegionPartV2Dto; label: string; blocks: RegionBlockDto[]; pageCount: number; material?: boolean; onChange: (patch: PartPatch) => void
}) {
  const replacements = [...new Set([...blocks.filter((b) => b.page_no === part.page_no && b.label_input !== false).map((b) => b.id), ...(part.replaces_block_ids ?? [])])]
  return <>
    <p className="text-[11px] text-slate-500">{part.part_id} · 来源 {part.source} · 原块 {part.block_ids.join('、') || '无'} · 栏 {part.column}</p>
    <div className="grid grid-cols-2 gap-2">
      <label className="grid gap-1 text-xs">页码<input aria-label={`${label} 页码`} type="number" min={1} max={pageCount} step={1} value={part.page_no} onChange={(event) => {
        const value = Number(event.target.value)
        if (Number.isInteger(value) && value >= 1 && value <= pageCount) onChange({ page_no: value })
      }} className="rounded border p-2" /></label>
      <label className="grid gap-1 text-xs">片段角色<select aria-label={`${label} 角色`} value={part.role} disabled={material} onChange={(event) => {
        const role = REGION_ROLES.find((value) => value === event.target.value)
        if (role) onChange({ role })
      }} className="rounded border p-2">
        {REGION_ROLES.map((role) => <option key={role} value={role} disabled={role === 'material' && !material}>{roleLabels[role]} ({role})</option>)}
      </select></label>
    </div>
    <RegionRectFields rect={part.rect} label={label} onChange={(rect) => onChange({ rect })} />
    <p className="text-[11px] text-slate-500">坐标范围 0..1000，保存保留两位小数；先对照原页再精调。</p>
    <label className="grid gap-1 text-xs">人工修改理由（可选）
      <textarea aria-label={`${label} 修改理由`} maxLength={200} rows={2} value={part.reason ?? ''} onChange={(event) => onChange({ reason: event.target.value })} className="rounded border p-2" />
    </label>
    <details className="text-xs"><summary className="cursor-pointer">替代源块（原始证据不会删除）</summary>
      <div className="mt-2 flex max-h-32 flex-wrap gap-2 overflow-auto">{replacements.map((id) => <label key={id} className="flex gap-1">
        <input type="checkbox" aria-label={`${label} 替代块 ${id}`} checked={part.replaces_block_ids?.includes(id) ?? false} onChange={(event) => onChange({ replaces_block_ids: event.target.checked ? [...(part.replaces_block_ids ?? []), id] : (part.replaces_block_ids ?? []).filter((value) => value !== id) })} />{id}
      </label>)}</div>
    </details>
  </>
}
