'use client'

import { useEffect, useId, useRef, useState, useSyncExternalStore } from 'react'

import type { QuestionListParams, TextbookNode, TextbookScope, TextbookState } from '@/lib/api'
import { nodeLabel, useTextbookCatalog } from './textbook-ui'

type Filters = Pick<QuestionListParams, 'textbook_node' | 'textbook_scope' | 'textbook_state'>

const mobileQuery = '(max-width: 639px)'
function observeWidth(notify: () => void) {
  const media = window.matchMedia?.(mobileQuery)
  media?.addEventListener('change', notify)
  return () => media?.removeEventListener('change', notify)
}

export function TextbookFilter({ value, onChange, open, onOpenChange, counts, needsSearch, disabled }: {
  value: Filters
  onChange: (value: Filters) => void
  open: boolean
  onOpenChange: (open: boolean) => void
  counts?: Record<string, number>
  needsSearch: boolean
  disabled?: boolean
}) {
  const id = useId()
  const trigger = useRef<HTMLButtonElement>(null)
  const drawer = useRef<HTMLDialogElement>(null)
  const mobile = useSyncExternalStore(observeWidth, () => window.matchMedia?.(mobileQuery).matches ?? false, () => false)
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const { catalog, error, retry } = useTextbookCatalog(open)
  const selected = value.textbook_node ?? []
  const excludeLinks = value.textbook_state === 'unlinked' || value.textbook_state === 'skipped'
  useEffect(() => {
    if (!mobile || !open) return
    const dialog = drawer.current
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    dialog?.showModal()
    return () => {
      dialog?.close()
      document.body.style.overflow = overflow
    }
  }, [open, mobile])
  const close = () => {
    drawer.current?.close()
    onOpenChange(false)
    trigger.current?.focus({ preventScroll: true })
  }
  const children = new Map<string | null, TextbookNode[]>()
  const parentIds = new Map<string, string | null>()
  for (const node of catalog?.nodes ?? []) {
    const group = children.get(node.parent_id) ?? []
    group.push(node)
    children.set(node.parent_id, group)
    parentIds.set(node.id, node.parent_id)
  }
  const ancestors = new Set<string>()
  for (const item of selected) {
    for (let parent = parentIds.get(item); parent && !ancestors.has(parent); parent = parentIds.get(parent)) {
      ancestors.add(parent)
    }
  }
  const nodeList = (parent: string | null) => (
    <ul className={parent ? 'ml-3 border-l border-slate-200 pl-2' : 'space-y-1'}>
      {(children.get(parent) ?? []).map((node) => {
        const label = nodeLabel(node)
        const showChildren = expanded[node.id] ?? ancestors.has(node.id)
        return (
          <li key={node.id}>
            <div className="flex min-h-10 items-center gap-2">
              <label className="flex min-w-0 flex-1 items-center gap-2 py-2 text-sm text-slate-800">
                <input type="checkbox" checked={selected.includes(node.id)} disabled={disabled || excludeLinks}
                  onChange={(event) => onChange({
                    ...value, textbook_node: event.target.checked ? [...selected, node.id] : selected.filter((entry) => entry !== node.id),
                  })} />
                <span className={parent ? '' : 'font-semibold'}>{label}</span>
                {counts && <span className="text-xs tabular-nums text-slate-500">({counts[node.id] ?? 0})</span>}
              </label>
              {children.has(node.id) && <button type="button" className="shrink-0 p-2 text-xs text-indigo-700"
                aria-label={`${showChildren ? '收起' : '展开'} ${label}`} aria-expanded={showChildren}
                onClick={() => setExpanded({ ...expanded, [node.id]: !showChildren })}>
                {showChildren ? '收起' : '展开'}
              </button>}
            </div>
            {children.has(node.id) && showChildren && nodeList(node.id)}
          </li>
        )
      })}
    </ul>
  )
  const controls = open && (
    <>
      <div className="sticky top-0 z-10 mb-2 flex flex-wrap items-center gap-3 border-b border-slate-200 bg-white py-2">
        <label className="text-sm">关联范围 <select aria-label="教材关联范围" value={value.textbook_scope ?? 'primary'} disabled={disabled || excludeLinks}
          onChange={(event) => onChange({ ...value, textbook_scope: event.target.value as TextbookScope })}>
          <option value="primary">仅主考</option><option value="supporting">含辅助</option><option value="all">全部关联</option>
        </select></label>
        <label className="text-sm">教材状态 <select aria-label="教材状态" value={value.textbook_state ?? ''} disabled={disabled}
          onChange={(event) => {
            const state = event.target.value as TextbookState | ''
            onChange({ ...value, textbook_state: state || undefined,
              ...(state === 'unlinked' || state === 'skipped' ? { textbook_node: [], textbook_scope: undefined } : {}) })
          }}>
          <option value="">全部</option><option value="linked">已关联</option>
          <option value="unlinked">未关联</option><option value="skipped">暂不关联</option>
        </select></label>
        {selected.length > 0 && <button type="button" className="text-sm text-indigo-700" disabled={disabled}
          onClick={() => onChange({ ...value, textbook_node: [] })}>清空章节</button>}
        <button type="button" onClick={close} className="ml-auto rounded-md border px-2 py-1 text-sm">收起目录</button>
      </div>
      <p className="mb-2 text-xs text-slate-600">
        {excludeLinks ? '此状态不能同时选择章节。' : '支持多选，同题只显示一次。题数按已应用的其他条件计算。'}
        {mobile ? (needsSearch ? '点下方「搜索并更新题数」后，再展开查看。' : '点下方「应用筛选」查看结果。')
          : (needsSearch ? '点击搜索更新题数。' : '点击搜索应用筛选。')}
      </p>
      {error ? <p role="alert">{error} <button className="underline" type="button" onClick={retry}>重试目录</button></p>
        : catalog ? nodeList(null) : <p role="status">正在加载教材目录…</p>}
    </>
  )
  return (
    <section aria-label="教材筛选" className="border-t border-slate-200 pt-3" onKeyDown={(event) => {
      if (event.key === 'Escape' && open) { event.preventDefault(); close() }
    }}>
      <button type="button" ref={trigger} disabled={disabled && !open} onClick={() => onOpenChange(!open)}
        aria-expanded={open} aria-controls={open ? id : undefined}
        className="rounded-md border border-slate-300 px-3 py-2 text-sm font-medium text-slate-700">
        沪教版教材章节{selected.length ? `（已选 ${selected.length} 项）` : ''}
      </button>
      {open && (mobile ? (
        <dialog ref={drawer} id={id} aria-label="沪教版教材章节筛选"
          onCancel={(event) => { event.preventDefault(); close() }}
          className="fixed inset-x-0 top-auto bottom-0 m-0 max-h-[85dvh] w-full max-w-full overflow-y-auto rounded-t-2xl bg-white px-4 shadow-xl backdrop:bg-slate-950/35">
          {controls}
          <button type="button" disabled={disabled} className="sticky bottom-0 w-full rounded-md bg-slate-900 py-3 text-sm text-white"
            onClick={(event) => {
              const form = event.currentTarget.form
              if (form?.reportValidity()) { form.requestSubmit(); close() }
            }}>{needsSearch ? '搜索并更新题数' : '应用筛选'}</button>
        </dialog>
      ) : (
        <div id={id} className="mt-2 max-h-96 overflow-y-auto rounded-lg border border-slate-300 bg-white px-4 pb-3">
          {controls}
        </div>
      ))}
    </section>
  )
}
