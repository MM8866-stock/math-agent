// 模块职责：前端业务功能模块（frontend/src/features/imports/ZjwUrlForm.tsx）。
/**
 * 模块职责：组卷网链接导入表单，展示链接分类统计与学科、自动翻页选项。
 */

'use client'

import type { UrlClassificationResult } from './classifyUrls'


interface ZjwUrlFormProps {
  urls: string
  subject: string
  autoPaginate: boolean
  classification: UrlClassificationResult
  disabled: boolean
  onUrlsChange: (value: string) => void
  onSubjectChange: (value: string) => void
  onAutoPaginateChange: (value: boolean) => void
}

/** 渲染组卷网链接表单与分类计数；链接是否合法由外部归类结果决定。 */
export function ZjwUrlForm({
  urls,
  subject,
  autoPaginate,
  classification,
  disabled,
  onUrlsChange,
  onSubjectChange,
  onAutoPaginateChange,
}: ZjwUrlFormProps) {
  return (
    <div className="space-y-4">
      <label className="grid gap-1.5 text-sm font-medium text-slate-700">
        组卷网链接
        <textarea
          value={urls}
          disabled={disabled}
          onChange={(event) => onUrlsChange(event.target.value)}
          rows={7}
          placeholder="每行一个详情页或试卷列表页链接"
          className="resize-y rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm font-normal text-slate-900 outline-none focus:border-slate-500"
        />
      </label>
      <div className="flex flex-wrap gap-2 text-xs">
        <span className="rounded-full bg-emerald-50 px-2.5 py-1 text-emerald-700">详情页 {classification.detailCount}</span>
        <span className="rounded-full bg-blue-50 px-2.5 py-1 text-blue-700">列表页 {classification.listCount}</span>
        <span className="rounded-full bg-slate-100 px-2.5 py-1 text-slate-600">重复 {classification.duplicateCount}</span>
        <span className="rounded-full bg-red-50 px-2.5 py-1 text-red-700">无效 {classification.invalidCount}</span>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          学科
          <select
            value={subject}
            disabled={disabled}
            onChange={(event) => onSubjectChange(event.target.value)}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-900"
          >
            <option value="math">数学</option>
            <option value="physics">物理</option>
            <option value="chemistry">化学</option>
          </select>
        </label>
        <label className="flex items-center gap-2 self-end rounded-lg border border-slate-200 px-3 py-2.5 text-sm text-slate-700">
          <input
            type="checkbox"
            checked={autoPaginate}
            disabled={disabled}
            onChange={(event) => onAutoPaginateChange(event.target.checked)}
          />
          自动翻页直到没有下一页
        </label>
      </div>
      <p className="rounded-lg bg-blue-50 px-3 py-2 text-xs leading-5 text-blue-800">
        自动采集不限制列表页数和新试卷数量，遇到无下一页时正常结束；重复试卷会跳过，可在导入中心提前取消。
      </p>
    </div>
  )
}
