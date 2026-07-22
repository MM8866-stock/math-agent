'use client'

import type { PaperPatchDto } from '@/lib/api'


interface PaperMetadataFormProps {
  value: PaperPatchDto
  saving: boolean
  onChange: (value: PaperPatchDto) => void
  onSave: () => void
}

export function PaperMetadataForm({ value, saving, onChange, onSave }: PaperMetadataFormProps) {
  return (
    <section aria-label="试卷信息" className="grid gap-4 rounded-xl border border-slate-200 bg-white p-5">
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <label className="grid gap-1.5 text-sm font-medium text-slate-700 md:col-span-2 xl:col-span-3">
          试卷标题
          <input
            value={value.paper_title || ''}
            disabled={saving}
            onChange={(event) => onChange({ ...value, paper_title: event.target.value })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          />
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          年份
          <input
            type="number"
            value={value.exam_year ?? ''}
            disabled={saving}
            onChange={(event) =>
              onChange({
                ...value,
                exam_year: event.target.value ? Number(event.target.value) : null,
              })
            }
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          />
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          地区
          <input
            value={value.region || ''}
            disabled={saving}
            onChange={(event) => onChange({ ...value, region: event.target.value || null })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          />
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          考试类型
          <input
            value={value.exam_type || ''}
            disabled={saving}
            onChange={(event) => onChange({ ...value, exam_type: event.target.value || null })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          />
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          学科
          <select
            value={value.subject || ''}
            disabled={saving}
            onChange={(event) => onChange({ ...value, subject: event.target.value || null })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          >
            <option value="">未填写</option>
            <option value="math">数学</option>
            <option value="physics">物理</option>
            <option value="chemistry">化学</option>
          </select>
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          年级
          <input
            value={value.grade || ''}
            disabled={saving}
            onChange={(event) => onChange({ ...value, grade: event.target.value || null })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          />
        </label>
      </div>
      <div>
        <button
          type="button"
          disabled={saving || !value.paper_title?.trim()}
          onClick={onSave}
          className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
        >
          {saving ? '保存中' : '保存试卷信息'}
        </button>
      </div>
    </section>
  )
}
