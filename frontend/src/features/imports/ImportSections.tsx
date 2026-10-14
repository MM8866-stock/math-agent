'use client'

import { FileText, Globe2 } from 'lucide-react'

import type { ImportCompletion, ImportSource } from '@/lib/api'

interface ImportSectionsProps {
  source: ImportSource
  completion: ImportCompletion
  disabled: boolean
  onChange: (source: ImportSource, completion: ImportCompletion) => void
}

const sources = [
  { value: 'zjw', label: '组卷网', icon: Globe2 },
  { value: 'local_upload', label: 'PDF 导入', icon: FileText },
] as const

const groups = [
  { value: 'other', label: '其他任务' },
  { value: 'completed', label: '已完成' },
] as const

/** 导入来源与完成分组的受控切换入口。 */
export function ImportSections({ source, completion, disabled, onChange }: ImportSectionsProps) {
  return (
    <section aria-label="导入任务分区" className="space-y-4">
      <div role="group" aria-label="任务来源" className="flex gap-6 border-b border-slate-200">
        {sources.map(({ value, label, icon: Icon }) => (
          <button
            key={value}
            type="button"
            aria-pressed={source === value}
            disabled={disabled}
            onClick={() => onChange(value, completion)}
            className={`inline-flex items-center gap-2 border-b-2 px-1 pb-3 text-sm font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-50 ${source === value ? 'border-indigo-600 text-indigo-700' : 'border-transparent text-slate-500 hover:border-slate-300 hover:text-slate-800'}`}
          >
            <Icon aria-hidden="true" className="size-4" />
            {label}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <div role="group" aria-label="完成分组" className="inline-flex gap-1 rounded-xl bg-slate-200/60 p-1">
          {groups.map(({ value, label }) => (
            <button
              key={value}
              type="button"
              aria-pressed={completion === value}
              disabled={disabled}
              onClick={() => onChange(source, value)}
              className={`rounded-lg px-4 py-2 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-50 ${completion === value ? 'bg-white text-slate-950 shadow-xs' : 'text-slate-500 hover:text-slate-800'}`}
            >
              {label}
            </button>
          ))}
        </div>
        <p className="text-xs text-slate-500">
          {completion === 'other'
            ? '排队、处理中、待审核、失败与取消的任务'
            : '已结束的任务；仅识别评估不代表入库'}
        </p>
      </div>
    </section>
  )
}
