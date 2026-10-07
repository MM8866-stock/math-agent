// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportFilters.tsx）。
/**
 * 模块职责：导入列表的筛选表单（标题、状态、来源）。
 */

'use client'

import { Filter, RotateCcw, Search } from 'lucide-react'
import type { FormEvent } from 'react'


import type { ImportListParams } from '@/lib/api'

interface ImportFiltersProps {
  value: ImportListParams
  disabled?: boolean
  onChange: (value: ImportListParams) => void
  onSubmit: () => void
}

/** 渲染导入筛选表单，值变更即时回传，提交时触发查询。 */
export function ImportFilters({ value, disabled, onChange, onSubmit }: ImportFiltersProps) {
  const submit = (event: FormEvent) => {
    event.preventDefault()
    onSubmit()
  }

  const hasFilters = Boolean(value.title || value.status || value.source)

  const handleReset = () => {
    onChange({})
    onSubmit()
  }

  return (
    <form
      onSubmit={submit}
      className="card-elevated grid gap-3 rounded-xl border border-slate-200/80 bg-white p-4 md:grid-cols-[1fr_160px_160px_auto]"
    >
      <label className="grid gap-1.5 text-xs font-medium text-slate-600">
        试卷标题或文件名
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-slate-400" />
          <input
            value={value.title || ''}
            disabled={disabled}
            onChange={(event) => onChange({ ...value, title: event.target.value })}
            className="w-full rounded-lg border border-slate-300 bg-slate-50/50 py-2 pl-9 pr-3 text-sm text-slate-900 outline-none transition-colors placeholder:text-slate-400 focus:border-indigo-500 focus:bg-white focus:ring-2 focus:ring-indigo-500/20 disabled:cursor-not-allowed disabled:opacity-60"
            placeholder="输入关键词搜索"
          />
        </div>
      </label>
      <label className="grid gap-1.5 text-xs font-medium text-slate-600">
        状态
        <select
          value={value.status || ''}
          disabled={disabled}
          onChange={(event) => onChange({ ...value, status: event.target.value })}
          className="rounded-lg border border-slate-300 bg-slate-50/50 px-3 py-2 text-sm text-slate-900 outline-none transition-colors focus:border-indigo-500 focus:bg-white focus:ring-2 focus:ring-indigo-500/20 disabled:cursor-not-allowed disabled:opacity-60"
        >
          <option value="">全部状态</option>
          <option value="running">处理中</option>
          <option value="failed">处理失败</option>
          <option value="succeeded">已完成</option>
          <option value="cancelled">已取消</option>
        </select>
      </label>
      <label className="grid gap-1.5 text-xs font-medium text-slate-600">
        来源
        <select
          value={value.source || ''}
          disabled={disabled}
          onChange={(event) => onChange({ ...value, source: event.target.value })}
          className="rounded-lg border border-slate-300 bg-slate-50/50 px-3 py-2 text-sm text-slate-900 outline-none transition-colors focus:border-indigo-500 focus:bg-white focus:ring-2 focus:ring-indigo-500/20 disabled:cursor-not-allowed disabled:opacity-60"
        >
          <option value="">全部来源</option>
          <option value="zjw">组卷网</option>
          <option value="local_upload">本地文件</option>
        </select>
      </label>
      <div className="flex items-end gap-2">
        <button
          type="submit"
          disabled={disabled}
          className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white shadow-xs transition-all hover:bg-slate-800 active:scale-95 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Filter className="size-3.5" />
          筛选
        </button>
        {hasFilters && (
          <button
            type="button"
            disabled={disabled}
            onClick={handleReset}
            title="重置全部筛选条件"
            className="inline-flex items-center rounded-lg border border-slate-300 bg-white p-2 text-slate-600 transition-colors hover:bg-slate-100 hover:text-slate-900 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <RotateCcw className="size-4" />
          </button>
        )}
      </div>
    </form>
  )
}

