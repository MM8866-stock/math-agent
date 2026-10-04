// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportFilters.tsx）。
/**
 * 模块职责：导入列表的筛选表单（标题、状态、来源）。
 */

'use client'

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

  return (
    <form onSubmit={submit} className="grid gap-3 rounded-xl border border-slate-200 bg-white p-4 md:grid-cols-[1fr_160px_160px_auto]">
      <label className="grid gap-1 text-sm text-slate-600">
        试卷标题或文件名
        <input
          value={value.title || ''}
          disabled={disabled}
          onChange={(event) => onChange({ ...value, title: event.target.value })}
          className="rounded-lg border border-slate-300 px-3 py-2 text-slate-900 outline-none focus:border-slate-500"
          placeholder="输入关键词"
        />
      </label>
      <label className="grid gap-1 text-sm text-slate-600">
        状态
        <select
          value={value.status || ''}
          disabled={disabled}
          onChange={(event) => onChange({ ...value, status: event.target.value })}
          className="rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
        >
          <option value="">全部状态</option>
          <option value="running">处理中</option>
          <option value="failed">处理失败</option>
          <option value="succeeded">已完成</option>
          <option value="cancelled">已取消</option>
        </select>
      </label>
      <label className="grid gap-1 text-sm text-slate-600">
        来源
        <select
          value={value.source || ''}
          disabled={disabled}
          onChange={(event) => onChange({ ...value, source: event.target.value })}
          className="rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
        >
          <option value="">全部来源</option>
          <option value="zjw">组卷网</option>
          <option value="local_upload">本地文件</option>
        </select>
      </label>
      <button
        type="submit"
        disabled={disabled}
        className="self-end rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
      >
        筛选
      </button>
    </form>
  )
}
