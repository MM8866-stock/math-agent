/** 两库列表的显式排序控件，选择后由调用方立即发起服务器端查询。 */

import { useId } from 'react'

import { LIBRARY_SORT_OPTIONS, type LibrarySort } from '@/lib/view-models/library'

interface LibrarySortSelectProps {
  value: LibrarySort
  disabled: boolean
  onChange: (sort: LibrarySort) => void
  nameHint?: string
}

export function LibrarySortSelect({ value, disabled, onChange, nameHint }: LibrarySortSelectProps) {
  const id = useId()
  return (
    <div className="grid min-w-0 gap-1.5">
      <label htmlFor={id} className="text-xs font-medium text-slate-600">排序</label>
      <select
        id={id}
        value={`${value.sort_by}:${value.sort_order}`}
        disabled={disabled}
        aria-describedby={nameHint ? `${id}-hint` : undefined}
        onChange={(event) => {
          const option = LIBRARY_SORT_OPTIONS.find((item) => item.value === event.target.value)
          if (option) onChange(option.sort)
        }}
        className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none transition-colors focus:border-indigo-500 focus:ring-2 focus:ring-indigo-500/20 disabled:opacity-50"
      >
        {LIBRARY_SORT_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
      </select>
      {nameHint ? <p id={`${id}-hint`} className="text-xs font-normal text-slate-500">{nameHint}</p> : null}
    </div>
  )
}
