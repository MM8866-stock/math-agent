/** 试卷库筛选条件校验、组卷网分栏状态与查询参数转换，日期固定采用上海时区。 */

import type { PaperListParams } from '@/lib/api/types'
import { formatLibraryDate, librarySourceLabel } from './library'
import { ZUJUAN_EARLIER_YEAR_MAX } from './zujuan-filters'

export interface PaperFilters {
  q: string
  source: string
  grade?: string
  semester?: string
  yearFilter?: string
  region?: string
  school?: string
  examType?: string
  createdFrom: string
  createdTo: string
}

export const EMPTY_PAPER_FILTERS: PaperFilters = {
  q: '',
  source: '',
  grade: '',
  semester: '',
  yearFilter: '',
  region: '',
  school: '',
  examType: '',
  createdFrom: '',
  createdTo: '',
}

type PaperFilterResult =
  | { params: PaperListParams; error: null }
  | { params: null; error: string }

function isCalendarDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) return false
  const date = new Date(`${value}T00:00:00.000Z`)
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value
}

/** 日期范围为 [开始日零点, 结束日次日零点)，结束日期包含整日；同时转换年份/年级/区属/类型。 */
export function buildPaperFilters(filters: PaperFilters): PaperFilterResult {
  const { createdFrom, createdTo } = filters
  if ((createdFrom && !isCalendarDate(createdFrom)) || (createdTo && !isCalendarDate(createdTo))) {
    return { params: null, error: '请输入有效的入库日期。' }
  }
  if (createdFrom && createdTo && createdFrom > createdTo) {
    return { params: null, error: '入库开始日期不能晚于结束日期。' }
  }
  const from = createdFrom ? new Date(`${createdFrom}T00:00:00+08:00`) : null
  const to = createdTo ? new Date(`${createdTo}T00:00:00+08:00`) : null
  if (to) to.setUTCDate(to.getUTCDate() + 1)

  const parsedYear = filters.yearFilter && /^\d{4}$/.test(filters.yearFilter) ? Number(filters.yearFilter) : undefined
  const examYearMax = filters.yearFilter === 'earlier' ? ZUJUAN_EARLIER_YEAR_MAX : undefined
  const params: PaperListParams = {
    q: filters.q.trim() || undefined,
    source: filters.source || undefined,
    created_from: from?.toISOString(),
    created_to: to?.toISOString(),
  }
  if (filters.grade) params.grade = filters.grade
  if (filters.semester) params.semester = filters.semester
  if (parsedYear !== undefined) params.exam_year = parsedYear
  if (examYearMax !== undefined) params.exam_year_max = examYearMax
  if (filters.region) params.region = filters.region
  if (filters.school?.trim()) params.school = filters.school.trim()
  if (filters.examType) params.exam_type = filters.examType

  return { params, error: null }
}

/** 显示成功应用的条件，让输入框中的草稿不会被误认作当前列表条件。 */
export function describePaperFilters(params: PaperListParams): string {
  const parts: string[] = []
  if (params.exam_type) parts.push(params.exam_type)
  if (params.grade) parts.push(`${params.grade}${params.semester || ''}`)
  if (params.exam_year !== undefined) parts.push(`${params.exam_year}年`)
  else if (params.exam_year_max !== undefined) parts.push(`${params.exam_year_max}年及以前`)
  if (params.region) parts.push(params.region)
  if (params.school) parts.push(`学校“${params.school}”`)
  if (params.q) parts.push(`关键词“${params.q}”`)
  if (params.source) parts.push(librarySourceLabel(params.source))
  const from = params.created_from ? formatLibraryDate(params.created_from).slice(0, 10) : ''
  const to = params.created_to
    ? formatLibraryDate(new Date(new Date(params.created_to).getTime() - 1).toISOString()).slice(0, 10)
    : ''
  if (from && to) parts.push(`入库日期 ${from} 至 ${to}`)
  else if (from) parts.push(`入库日期 ${from} 起`)
  else if (to) parts.push(`入库日期 ${to} 及以前`)
  return parts.join(' · ') || '全部试卷'
}
