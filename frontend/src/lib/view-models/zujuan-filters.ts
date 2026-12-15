/** 仿组卷网题库/试卷库共用筛选维度、上海十六区目录与年级/年份/考试类型配置。 */

export const SHANGHAI_DISTRICT_VALUES = [
  '上海黄浦区',
  '上海徐汇区',
  '上海长宁区',
  '上海静安区',
  '上海普陀区',
  '上海虹口区',
  '上海杨浦区',
  '上海闵行区',
  '上海宝山区',
  '上海嘉定区',
  '上海浦东新区',
  '上海金山区',
  '上海松江区',
  '上海青浦区',
  '上海奉贤区',
  '上海崇明区',
] as const

export interface FilterChipOption {
  label: string
  value: string
}

export const ZUJUAN_REGION_OPTIONS: readonly FilterChipOption[] = [
  { label: '上海（全部）', value: '上海' },
  ...SHANGHAI_DISTRICT_VALUES.map((district) => ({
    label: district.slice(2),
    value: district,
  })),
  { label: '全国', value: '全国' },
  { label: '湖北武汉', value: '湖北武汉' },
]

export const ZUJUAN_EARLIER_YEAR_MAX = 2019

export const ZUJUAN_YEAR_OPTIONS: readonly FilterChipOption[] = [
  { label: '2027', value: '2027' },
  { label: '2026', value: '2026' },
  { label: '2025', value: '2025' },
  { label: '2024', value: '2024' },
  { label: '2023', value: '2023' },
  { label: '2022', value: '2022' },
  { label: '2021', value: '2021' },
  { label: '2020', value: '2020' },
  { label: '更早以前', value: 'earlier' },
]

export interface GradeSemesterOption {
  label: string
  value: string
  grade: string
  semester?: string
}

export const ZUJUAN_GRADE_OPTIONS: readonly GradeSemesterOption[] = [
  { label: '高三', value: '高三', grade: '高三' },
  { label: '高三上学期', value: '高三|上学期', grade: '高三', semester: '上学期' },
  { label: '高三下学期', value: '高三|下学期', grade: '高三', semester: '下学期' },
  { label: '高二', value: '高二', grade: '高二' },
  { label: '高二上学期', value: '高二|上学期', grade: '高二', semester: '上学期' },
  { label: '高二下学期', value: '高二|下学期', grade: '高二', semester: '下学期' },
  { label: '高一', value: '高一', grade: '高一' },
  { label: '高一上学期', value: '高一|上学期', grade: '高一', semester: '上学期' },
  { label: '高一下学期', value: '高一|下学期', grade: '高一', semester: '下学期' },
]

export type ZujuanSectionKey = 'all' | 'stage_test' | 'gaokao' | 'topic'

export interface ZujuanSectionConfig {
  key: ZujuanSectionKey
  label: string
  examTypes: readonly string[]
}

export const ZUJUAN_SECTIONS: readonly ZujuanSectionConfig[] = [
  {
    key: 'all',
    label: '全部试卷',
    examTypes: [
      '阶段检测',
      '期中',
      '期末',
      '开学考试',
      '一模',
      '二模',
      '三模',
      '高考真题',
      '学业水平考试',
      '强基计划',
      '一轮复习',
      '二轮复习',
      '专题练习',
      '模拟预测',
    ],
  },
  {
    key: 'stage_test',
    label: '阶段测试',
    examTypes: ['阶段检测', '期中', '期末', '开学考试'],
  },
  {
    key: 'gaokao',
    label: '高考备考',
    examTypes: ['一模', '二模', '三模', '高考真题', '模拟预测', '学业水平考试', '强基计划'],
  },
  {
    key: 'topic',
    label: '复习专题',
    examTypes: ['一轮复习', '二轮复习', '专题练习'],
  },
]

export function encodeGradeSemester(grade?: string, semester?: string): string {
  if (!grade) return ''
  return semester ? `${grade}|${semester}` : grade
}

export function decodeGradeSemester(encoded: string): { grade?: string; semester?: string } {
  const found = ZUJUAN_GRADE_OPTIONS.find((item) => item.value === encoded)
  if (found) return { grade: found.grade, semester: found.semester }
  return encoded ? { grade: encoded } : {}
}

export function sectionForExamType(examType?: string): ZujuanSectionKey {
  if (!examType) return 'all'
  const match = ZUJUAN_SECTIONS.find((sec) => sec.key !== 'all' && sec.examTypes.includes(examType))
  return match?.key ?? 'all'
}

export function regionDisplayLabel(region?: string | null): string | null {
  if (!region) return null
  return region
}
