// 模块职责：两库列表共用工具（来源文案、上海时间、排序与日期区间）单元测试。

import { describe, expect, it } from 'vitest'

import {
  DEFAULT_LIBRARY_SORT,
  LIBRARY_SORT_OPTIONS,
  formatLibraryDate,
  librarySourceLabel,
  toLibrarySort,
} from '@/lib/view-models/library'
import {
  EMPTY_PAPER_FILTERS,
  buildPaperFilters,
  describePaperFilters,
} from '@/lib/view-models/paper-filters'


describe('library listing helpers', () => {
  it('labels the two supported providers and falls back for unknown ones', () => {
    expect(librarySourceLabel('zjw')).toBe('组卷网')
    expect(librarySourceLabel('local_upload')).toBe('PDF 上传')
    expect(librarySourceLabel('future_provider')).toBe('其他来源')
  })

  it('formats entry time in Asia/Shanghai regardless of the host timezone', () => {
    // UTC 零点在上海是同日 08:00；UTC 前一日 16:30 是上海当日 00:30。
    expect(formatLibraryDate('2026-07-12T00:00:00Z')).toBe('2026-07-12 08:00')
    expect(formatLibraryDate('2026-07-11T16:30:00Z')).toBe('2026-07-12 00:30')
    // 带偏移的时间按同一瞬间换算，不按字符串字面量显示。
    expect(formatLibraryDate('2026-07-12T08:00:00+08:00')).toBe('2026-07-12 08:00')
  })

  it('shows a dash instead of inventing a time for missing or invalid values', () => {
    expect(formatLibraryDate(null)).toBe('—')
    expect(formatLibraryDate(undefined)).toBe('—')
    expect(formatLibraryDate('')).toBe('—')
    expect(formatLibraryDate('   ')).toBe('—')
    expect(formatLibraryDate('not-a-date')).toBe('—')
  })

  it('offers exactly the four server-side sort combinations with created_at desc first', () => {
    expect(LIBRARY_SORT_OPTIONS.map((option) => `${option.sort.sort_by}:${option.sort.sort_order}`))
      .toEqual(['created_at:desc', 'created_at:asc', 'name:asc', 'name:desc'])
    expect(DEFAULT_LIBRARY_SORT).toEqual({ sort_by: 'created_at', sort_order: 'desc' })
    expect(new Set(LIBRARY_SORT_OPTIONS.map((option) => option.value)).size).toBe(4)
  })

  it('defaults a partial sort to created_at desc', () => {
    expect(toLibrarySort({})).toEqual({ sort_by: 'created_at', sort_order: 'desc' })
    expect(toLibrarySort({ sort_by: 'name' })).toEqual({ sort_by: 'name', sort_order: 'desc' })
    expect(toLibrarySort({ sort_by: 'name', sort_order: 'asc' }))
      .toEqual({ sort_by: 'name', sort_order: 'asc' })
  })
})

describe('paper filter date range', () => {
  it('turns Shanghai calendar days into a closed-open instant range', () => {
    const result = buildPaperFilters({ ...EMPTY_PAPER_FILTERS, createdFrom: '2026-10-01', createdTo: '2026-10-02' })

    expect(result.error).toBeNull()
    // 上海 2026-10-01 00:00 == 2026-09-30T16:00Z；结束日次日零点作为开区间上界。
    expect(result.params?.created_from).toBe('2026-09-30T16:00:00.000Z')
    expect(result.params?.created_to).toBe('2026-10-02T16:00:00.000Z')
  })

  it('accepts a single-sided range', () => {
    const fromOnly = buildPaperFilters({ ...EMPTY_PAPER_FILTERS, createdFrom: '2026-10-01' })
    expect(fromOnly.params?.created_from).toBe('2026-09-30T16:00:00.000Z')
    expect(fromOnly.params?.created_to).toBeUndefined()

    const toOnly = buildPaperFilters({ ...EMPTY_PAPER_FILTERS, createdTo: '2026-10-02' })
    expect(toOnly.params?.created_from).toBeUndefined()
    expect(toOnly.params?.created_to).toBe('2026-10-02T16:00:00.000Z')
  })

  it('treats the same start and end day as one whole Shanghai day', () => {
    const result = buildPaperFilters({ ...EMPTY_PAPER_FILTERS, createdFrom: '2026-10-02', createdTo: '2026-10-02' })

    expect(result.error).toBeNull()
    expect(result.params?.created_from).toBe('2026-10-01T16:00:00.000Z')
    expect(result.params?.created_to).toBe('2026-10-02T16:00:00.000Z')
  })

  it('rejects a reversed range without producing params', () => {
    const result = buildPaperFilters({ ...EMPTY_PAPER_FILTERS, createdFrom: '2026-10-05', createdTo: '2026-10-01' })

    expect(result.params).toBeNull()
    expect(result.error).toBeTruthy()
  })

  it('rejects calendar values that are not real dates', () => {
    for (const value of ['2026-02-30', '2026-13-01', '20261001', '2026-1-1']) {
      const result = buildPaperFilters({ ...EMPTY_PAPER_FILTERS, createdFrom: value })
      expect(result.params, value).toBeNull()
      expect(result.error, value).toBeTruthy()
    }
  })

  it('omits blank keyword and source instead of sending empty filters', () => {
    const result = buildPaperFilters({ q: '  ', source: '', createdFrom: '', createdTo: '' })

    expect(result.error).toBeNull()
    expect(result.params).toEqual({
      q: undefined,
      source: undefined,
      created_from: undefined,
      created_to: undefined,
    })
  })

  it('describes the applied conditions without exposing the raw ISO instants', () => {
    const described = describePaperFilters({
      q: '徐汇',
      source: 'zjw',
      created_from: '2026-09-30T16:00:00.000Z',
      created_to: '2026-10-02T16:00:00.000Z',
    })

    expect(described).toContain('徐汇')
    expect(described).toContain('组卷网')
    expect(described).toContain('2026-10-01')
    expect(described).toContain('2026-10-02')
    expect(described).not.toContain('T16:00')
  })
})
