// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/RegionRectFields.tsx）。

'use client'

import { quantizeRegionRect } from './regionV2Draft'

export function RegionRectFields({ rect, label, onChange }: {
  rect: readonly number[]
  label: string
  onChange: (rect: number[]) => void
}) {
  return <div className="grid grid-cols-4 gap-2">
    {['左', '上', '右', '下'].map((name, index) => <label key={name} className="text-xs text-slate-600">
      {name}
      <input aria-label={`${label} ${name}`} type="number" min={0} max={1000} step={0.01} value={rect[index] ?? 0}
        onChange={(event) => {
          const value = Number(event.target.value)
          if (Number.isFinite(value)) onChange(quantizeRegionRect(rect.map((item, offset) => offset === index ? value : item)))
        }}
        className="mt-1 w-full rounded border border-slate-300 px-2 py-1 text-sm disabled:opacity-50" />
    </label>)}
  </div>
}
