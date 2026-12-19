// 模块职责：前端业务功能模块（frontend/src/features/papers/PaperMetadataForm.tsx）。
/**
 * 模块职责：试卷元数据编辑表单（标题、地区、年份、考试类型与年级）。
 */

'use client'

import type { PaperPatchDto } from '@/lib/api'
import { isKnownSubject, SUBJECT_OPTIONS } from '@/lib/subjects'
import { SHANGHAI_DISTRICT_VALUES } from '@/lib/view-models/zujuan-filters'

const regions = [
  '全国', '上海', ...SHANGHAI_DISTRICT_VALUES,
  '北京', '天津', '河北', '山西', '内蒙古', '辽宁', '吉林', '黑龙江',
  '江苏', '浙江', '安徽', '福建', '江西', '山东', '河南', '湖北', '湖北武汉',
  '湖南', '广东', '广西', '海南', '重庆', '四川', '贵州', '云南', '西藏',
  '陕西', '甘肃', '青海', '宁夏', '新疆', '香港', '澳门', '台湾',
] as const
const examTypes = [
  '阶段检测', '期中', '期末', '开学考试', '一模', '二模', '三模',
  '高考真题', '一轮复习', '二轮复习', '专题练习', '学业水平考试',
  '强基计划', '模拟预测', '月考', '模拟', '联考', '统考', '单元测试', '竞赛', '其他',
] as const
const grades = [
  '高一', '高二', '高三', '初一', '初二', '初三',
  '小学一年级', '小学二年级', '小学三年级', '小学四年级', '小学五年级', '小学六年级',
] as const

// 历史数据可能不在候选列表里，此时补一个「当前值」选项，避免静默改写。
function currentValueOption(value: string | null | undefined, options: readonly string[]) {
  return value && !options.includes(value) ? <option value={value}>{value}（当前值）</option> : null
}


interface PaperMetadataFormProps {
  value: PaperPatchDto
  saving: boolean
  onChange: (value: PaperPatchDto) => void
  onSave: () => void
}

/** 渲染试卷元数据表单；下拉里会保留不在候选列表中的当前值。 */
export function PaperMetadataForm({ value, saving, onChange, onSave }: PaperMetadataFormProps) {
  const currentYear = new Date().getFullYear()
  const years = Array.from({ length: currentYear - 1990 + 2 }, (_, index) => currentYear + 1 - index)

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
          <select
            value={value.exam_year ?? ''}
            disabled={saving}
            onChange={(event) => onChange({ ...value, exam_year: event.target.value ? Number(event.target.value) : null })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          >
            <option value="">未填写</option>
            {value.exam_year !== null && value.exam_year !== undefined && !years.includes(value.exam_year) ? (
              <option value={value.exam_year}>{value.exam_year}年（当前值）</option>
            ) : null}
            {years.map((year) => <option key={year} value={year}>{year}年</option>)}
          </select>
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          地区
          <select
            value={value.region || ''}
            disabled={saving}
            onChange={(event) => onChange({ ...value, region: event.target.value || null })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          >
            <option value="">未填写</option>
            {currentValueOption(value.region, regions)}
            {regions.map((region) => <option key={region} value={region}>{region}</option>)}
          </select>
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          学校
          <input
            type="text"
            maxLength={128}
            value={value.school ?? ''}
            disabled={saving}
            placeholder="例如：复旦大学附属中学"
            onChange={(event) => onChange({ ...value, school: event.target.value || null })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950 placeholder:text-slate-400"
          />
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          考试类型
          <select
            value={value.exam_type || ''}
            disabled={saving}
            onChange={(event) => onChange({ ...value, exam_type: event.target.value || null })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          >
            <option value="">未填写</option>
            {currentValueOption(value.exam_type, examTypes)}
            {examTypes.map((examType) => <option key={examType} value={examType}>{examType}</option>)}
          </select>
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
            {value.subject && !isKnownSubject(value.subject) ? (
              <option value={value.subject}>{value.subject}（当前值）</option>
            ) : null}
            {SUBJECT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
        </label>
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          年级
          <select
            value={value.grade || ''}
            disabled={saving}
            onChange={(event) => onChange({ ...value, grade: event.target.value || null })}
            className="rounded-lg border border-slate-300 px-3 py-2 font-normal text-slate-950"
          >
            <option value="">未填写</option>
            {currentValueOption(value.grade, grades)}
            {grades.map((grade) => <option key={grade} value={grade}>{grade}</option>)}
          </select>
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
