/** 两库共用的来源文案、服务器端排序选项与上海时区时间展示。 */

import type { LibrarySortParams } from '@/lib/api/types'

export type LibrarySort = Required<LibrarySortParams>

export const DEFAULT_LIBRARY_SORT: LibrarySort = { sort_by: 'created_at', sort_order: 'desc' }

export const LIBRARY_SORT_OPTIONS: readonly { value: string; label: string; sort: LibrarySort }[] = [
  { value: 'created_at:desc', label: '入库时间：由新到旧', sort: DEFAULT_LIBRARY_SORT },
  { value: 'created_at:asc', label: '入库时间：由旧到新', sort: { sort_by: 'created_at', sort_order: 'asc' } },
  { value: 'name:asc', label: '名称：升序', sort: { sort_by: 'name', sort_order: 'asc' } },
  { value: 'name:desc', label: '名称：降序', sort: { sort_by: 'name', sort_order: 'desc' } },
]

export function toLibrarySort(params: LibrarySortParams): LibrarySort {
  return {
    sort_by: params.sort_by ?? DEFAULT_LIBRARY_SORT.sort_by,
    sort_order: params.sort_order ?? DEFAULT_LIBRARY_SORT.sort_order,
  }
}

export function librarySourceLabel(provider: string): string {
  if (provider === 'local_upload') return 'PDF 上传'
  if (provider === 'zjw') return '组卷网'
  return '其他来源'
}

const libraryDateFormat = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  calendar: 'gregory',
  numberingSystem: 'latn',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

/** 不依赖浏览器时区；无效或缺失时间不冒充真实入库时间。 */
export function formatLibraryDate(value: string | null | undefined): string {
  if (!value?.trim()) return '—'
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return '—'
  const parts = libraryDateFormat.formatToParts(date)
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((item) => item.type === type)?.value ?? ''
  return `${part('year').padStart(4, '0')}-${part('month')}-${part('day')} ${part('hour')}:${part('minute')}`
}
