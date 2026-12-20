// 模块职责：前端业务功能模块（frontend/src/features/imports/ZjwUrlForm.tsx）。
/**
 * 模块职责：组卷网链接导入表单，展示链接分类统计与学科、自动翻页选项。
 */

'use client'

import { Sparkles } from 'lucide-react'
import { toast } from 'sonner'

import {
  HIGH_SCHOOL_GRADE_OPTIONS,
  isHighSchoolGrade,
  isShanghaiRolloutSubject,
  shanghaiRolloutLabel,
  SUBJECT_OPTIONS,
} from '@/lib/subjects'
import type { UrlClassificationResult } from './classifyUrls'


interface ZjwUrlFormProps {
  urls: string
  subject: string
  grade?: string
  autoPaginate: boolean
  classification: UrlClassificationResult
  disabled: boolean
  onUrlsChange: (value: string) => void
  onSubjectChange: (value: string) => void
  onGradeChange?: (value: string) => void
  onAutoPaginateChange: (value: boolean) => void
}

/** 渲染组卷网链接表单与分类计数；链接是否合法由外部归类结果决定。 */
export function ZjwUrlForm({
  urls,
  subject,
  grade = '',
  autoPaginate,
  classification,
  disabled,
  onUrlsChange,
  onSubjectChange,
  onGradeChange,
  onAutoPaginateChange,
}: ZjwUrlFormProps) {
  const shanghaiRollout = isShanghaiRolloutSubject(subject)
  const rolloutTitle = shanghaiRolloutLabel(subject)
  const handleExtractUrls = () => {
    if (!urls.trim()) return
    const matches = urls.match(/https?:\/\/[^\s"'<>\u4e00-\u9fa5]+/gi)
    if (matches && matches.length > 0) {
      const unique = Array.from(new Set(matches.map((u) => u.trim())))
      onUrlsChange(unique.join('\n'))
      toast.success(`已提取出 ${unique.length} 条链接`)
    } else {
      toast.info('未在文本中识别到有效网址')
    }
  }

  return (
    <div className="space-y-4">
      <div>
        <div className="flex items-center justify-between pb-1.5">
          <label htmlFor="zjw-urls-textarea" className="text-sm font-medium text-slate-700">
            组卷网链接
          </label>
          <button
            type="button"
            disabled={disabled || !urls.trim()}
            onClick={handleExtractUrls}
            className="inline-flex items-center gap-1 text-xs font-medium text-indigo-600 transition-colors hover:text-indigo-800 disabled:opacity-40"
          >
            <Sparkles className="size-3.5" />
            <span>提纯提取链接</span>
          </button>
        </div>
        <textarea
          id="zjw-urls-textarea"
          aria-label="组卷网链接"
          value={urls}
          disabled={disabled}
          onChange={(event) => onUrlsChange(event.target.value)}
          rows={7}
          placeholder="每行一个详情页或试卷列表页链接；支持混杂说明文本后一键提纯"
          className="w-full resize-y rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm font-normal text-slate-900 outline-none focus:border-slate-500"
        />
      </div>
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
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-900 disabled:bg-slate-50"
          >
            {SUBJECT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
        </label>
        {shanghaiRollout ? (
          <label className="grid gap-1.5 text-sm font-medium text-slate-700">
            年级（必选）
            <select
              value={grade}
              required
              aria-required="true"
              disabled={disabled}
              onChange={(event) => onGradeChange?.(event.target.value)}
              className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-900 disabled:bg-slate-50"
            >
              <option value="">请选择高一、高二或高三</option>
              {HIGH_SCHOOL_GRADE_OPTIONS.map((option) => (
                <option key={option} value={option}>{option}</option>
              ))}
            </select>
          </label>
        ) : null}
        <label className={`flex items-center gap-2 self-end rounded-lg border border-slate-200 px-3 py-2.5 text-sm text-slate-700 ${shanghaiRollout ? 'sm:col-span-2' : ''}`}>
          <input
            type="checkbox"
            checked={autoPaginate}
            disabled={disabled}
            onChange={(event) => onAutoPaginateChange(event.target.checked)}
          />
          自动翻页直到没有下一页
        </label>
      </div>
      {shanghaiRollout && !isHighSchoolGrade(grade) ? (
        <p className="text-xs leading-5 text-amber-800">
          {rolloutTitle}采集必须明确选择高一、高二或高三后才能开始导入。
        </p>
      ) : null}
      <p className="rounded-lg bg-blue-50 px-3 py-2 text-xs leading-5 text-blue-800">
        自动采集不限制列表页数和新试卷数量，遇到无下一页时正常结束；重复试卷会跳过，可在导入中心提前取消。
      </p>
    </div>
  )
}
