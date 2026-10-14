/** 两库共用的排序字段按钮，由页面负责使用已应用条件查询。 */

import type { LibrarySort } from '@/lib/view-models/library'

interface LibrarySortHeaderProps {
  field: LibrarySort['sort_by']
  value: LibrarySort
  disabled: boolean
  onChange: (sort: LibrarySort) => void
}

export function LibrarySortHeader({ field, value, disabled, onChange }: LibrarySortHeaderProps) {
  const label = field === 'name' ? '名称' : '入库时间'
  const active = value.sort_by === field
  const nextOrder = active
    ? value.sort_order === 'asc' ? 'desc' : 'asc'
    : field === 'name' ? 'asc' : 'desc'
  const currentLabel = active ? `当前${value.sort_order === 'asc' ? '升序' : '降序'}` : '当前未按此字段排序'
  const nextLabel = nextOrder === 'asc' ? '升序' : '降序'

  return (
    <button
      type="button"
      disabled={disabled}
      aria-label={`${label}，${currentLabel}，点击按${nextLabel}排序`}
      onClick={() => onChange({ sort_by: field, sort_order: nextOrder })}
      className={`inline-flex min-h-9 w-fit items-center gap-1.5 whitespace-nowrap rounded-md px-1 py-1 text-left text-xs font-medium transition-colors hover:bg-slate-200/70 focus-visible:outline-2 focus-visible:outline-indigo-500 disabled:cursor-not-allowed disabled:opacity-50 ${active ? 'text-indigo-700' : 'text-slate-600'}`}
    >
      {label}
      <span aria-hidden="true">{active ? value.sort_order === 'asc' ? '↑' : '↓' : '↕'}</span>
    </button>
  )
}
