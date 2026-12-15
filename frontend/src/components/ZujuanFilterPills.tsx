/** 仿组卷网横向标签筛选行与常见筛选面板。 */

'use client'

import { Search } from 'lucide-react'
import type { ReactNode } from 'react'

import {
  decodeGradeSemester,
  encodeGradeSemester,
  ZUJUAN_GRADE_OPTIONS,
  ZUJUAN_REGION_OPTIONS,
  ZUJUAN_YEAR_OPTIONS,
  type FilterChipOption,
} from '@/lib/view-models/zujuan-filters'

interface ZujuanFilterRowProps {
  label: string
  value: string
  options: readonly FilterChipOption[]
  disabled?: boolean
  allLabel?: string
  onChange: (value: string) => void
}

/** 渲染单行「标签：全部 + 若干可点击胶囊」的组卷网风格筛选行。 */
export function ZujuanFilterRow({
  label,
  value,
  options,
  disabled = false,
  allLabel = '全部',
  onChange,
}: ZujuanFilterRowProps) {
  const chipClass = (active: boolean) =>
    `rounded-md px-2.5 py-1 text-xs transition-colors disabled:opacity-50 ${
      active
        ? 'bg-blue-600 font-medium text-white shadow-2xs'
        : 'text-slate-700 hover:bg-blue-50 hover:text-blue-700'
    }`

  return (
    <div className="flex flex-wrap items-start gap-x-2 gap-y-1.5 text-xs">
      <span className="w-14 shrink-0 py-1 font-medium text-slate-500">{label}：</span>
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1">
        <button
          type="button"
          disabled={disabled}
          aria-pressed={value === ''}
          onClick={() => onChange('')}
          className={chipClass(value === '')}
        >
          {allLabel}
        </button>
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            disabled={disabled}
            aria-pressed={value === option.value}
            onClick={() => onChange(option.value)}
            className={chipClass(value === option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
    </div>
  )
}

interface ZujuanSchoolRowProps {
  inputId: string
  value: string
  disabled?: boolean
  onChange: (value: string) => void
  onClear: () => void
}

/** 渲染组卷网风格「学校：」行内检索框，与「地区：」标签对齐。 */
export function ZujuanSchoolRow({
  inputId,
  value,
  disabled = false,
  onChange,
  onClear,
}: ZujuanSchoolRowProps) {
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-xs">
      <label htmlFor={inputId} className="w-14 shrink-0 py-1 font-medium text-slate-500">
        学校：
      </label>
      <div className="relative w-full max-w-64">
        <Search aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-slate-400" />
        <input
          id={inputId}
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
          placeholder="请输入学校名称"
          className="w-full rounded-md border border-slate-300 bg-white py-1 pl-8 pr-7 text-xs text-slate-900 outline-none transition-colors placeholder:text-slate-400 focus:border-blue-500 focus:ring-2 focus:ring-blue-500/20 disabled:opacity-50"
        />
        {value ? (
          <button
            type="button"
            disabled={disabled}
            aria-label="清空学校筛选"
            onClick={onClear}
            className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600 disabled:opacity-50"
          >
            ×
          </button>
        ) : null}
      </div>
    </div>
  )
}

interface ZujuanStandardFilterRowsProps {
  grade?: string
  semester?: string
  yearValue: string
  region: string
  disabled?: boolean
  extraTopRows?: ReactNode
  extraBottomRows?: ReactNode
  onGradeChange: (next: { grade: string; semester: string }) => void
  onYearChange: (nextYear: string) => void
  onRegionChange: (nextRegion: string) => void
}

/** 共用的「年级 / 年份 / 地区（含上海十六区）」三行胶囊筛选组。 */
export function ZujuanStandardFilterRows({
  grade,
  semester,
  yearValue,
  region,
  disabled = false,
  extraTopRows,
  extraBottomRows,
  onGradeChange,
  onYearChange,
  onRegionChange,
}: ZujuanStandardFilterRowsProps) {
  const gradeOptions: FilterChipOption[] = ZUJUAN_GRADE_OPTIONS.map((item) => ({
    label: item.label,
    value: item.value,
  }))
  const encodedGrade = encodeGradeSemester(grade, semester)

  return (
    <div className="grid gap-2.5">
      {extraTopRows}
      <ZujuanFilterRow
        label="年级"
        value={encodedGrade}
        options={gradeOptions}
        disabled={disabled}
        onChange={(next) => {
          const decoded = decodeGradeSemester(next)
          onGradeChange({ grade: decoded.grade ?? '', semester: decoded.semester ?? '' })
        }}
      />
      <ZujuanFilterRow
        label="年份"
        value={yearValue}
        options={ZUJUAN_YEAR_OPTIONS}
        disabled={disabled}
        onChange={onYearChange}
      />
      <ZujuanFilterRow
        label="地区"
        value={region}
        options={ZUJUAN_REGION_OPTIONS}
        disabled={disabled}
        onChange={onRegionChange}
      />
      {extraBottomRows}
    </div>
  )
}
