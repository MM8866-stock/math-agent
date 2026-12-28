import type { CurriculumLevel, ExcludeLevel, RankingScope } from '@/lib/api/englishVocabulary'
import { ENGLISH_QUESTION_KIND_OPTIONS } from '@/lib/subjects'

export const levelLabels: Record<CurriculumLevel, string> = {
  primary: '小学', junior: '初中', senior_required: '高中必修', senior_elective: '高中选修', unlisted: '未收录',
}
export const field = 'h-9 max-w-full rounded-lg border border-slate-200 bg-white px-2.5 text-sm'
const excludeLevelLabels: Record<ExcludeLevel, string> = {
  none: '不排除', primary: '排除小学词汇', junior: '排除小学和初中词汇',
}

export function ExcludeLevelField({ value, onChange }: { value: ExcludeLevel; onChange: (level: ExcludeLevel) => void }) {
  return <label className="inline-flex items-center gap-2 text-sm">
    排除基础词汇
    <select aria-label="排除基础词汇" className={field} value={value} onChange={e => onChange(e.target.value as ExcludeLevel)}>
      {Object.entries(excludeLevelLabels).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
    </select>
  </label>
}

type Scope = RankingScope & { tested_only: boolean }

export function ScopeFields({ filters, years, ready, update }: {
  filters: Scope; years: number[]; ready: boolean; update: (change: Partial<Scope>) => void
}) {
  const { year_from, year_to, english_question_kind } = filters
  return <>
    <select className={field} aria-label="起始年份" value={year_from} onChange={e => update({ year_from: e.target.value })}>
      <option value="">起始年份</option>{years.map(y => <option disabled={!!year_to && y > Number(year_to)} key={y}>{y}</option>)}
    </select>
    <span className="text-slate-400">至</span>
    <select className={field} aria-label="结束年份" value={year_to} onChange={e => update({ year_to: e.target.value })}>
      <option value="">结束年份</option>{years.map(y => <option disabled={!!year_from && y < Number(year_from)} key={y}>{y}</option>)}
    </select>
    <select disabled={!ready} aria-label="英语题型" className={field} value={english_question_kind} onChange={e => update({ english_question_kind: e.target.value })}>
      <option value="">全部题型</option>
      {ENGLISH_QUESTION_KIND_OPTIONS.filter(o => !['translation', 'guided_writing'].includes(o.value)).map(o =>
        <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
    <label className="inline-flex items-center gap-2 px-2 text-sm">
      <input type="checkbox" checked={filters.tested_only} onChange={e => update({ tested_only: e.target.checked })} />只看考查位置
    </label>
  </>
}
