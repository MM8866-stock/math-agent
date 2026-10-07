// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/mockData.ts）。
/**
 * 模块职责：裁剪演示用的样例数据与草稿类型定义（旧版工作区共用）。
 */

/** 归一化矩形：x/y/width/height 均为 0..100 的页面百分比。 */
export interface CropRect {
  x: number
  y: number
  width: number
  height: number
}
/** 原片段来源字段允许的取值类型。 */
export type PartSourceValue = string | number | boolean | null | readonly string[] | readonly number[]

/** 演示草稿里的一个片段：所属页、矩形与可原样回传的来源字段。 */
export interface CropRegion extends CropRect {
  id: string
  page: number
  /** 保存时保留题干、续段、配图、答案等片段语义。旧清单可以没有。 */
  role?: string
  /**
   * 原片段上除页码、矩形、角色以外、可以原样回传的来源字段。
   * 人工新框只写 part_id 与 source，不伪造 block_ids，也不表达共享材料根协议。
   */
  sourceFields?: Readonly<Record<string, PartSourceValue>>
}

/** 演示草稿里的一道题：标签、备注、置信度、是否已核对与片段列表。 */
export interface CropQuestion {
  id: string
  label: string
  note: string
  confidence: number
  reviewed: boolean
  regions: CropRegion[]
}

/** 识别模式：视觉模型或 MinerU。 */
export type RecognitionMode = 'vision' | 'mineru'

/** 演示草稿：识别模式加题目列表。 */
export interface CropDraft {
  mode: RecognitionMode
  questions: CropQuestion[]
}

/** 演示试卷的固定页数。 */
export const PAGE_COUNT = 4

/** 演示用的初始草稿。 */
export const INITIAL_DRAFT: CropDraft = {
  mode: 'mineru',
  questions: [
    {
      id: 'q-1',
      label: '集合与运算',
      note: '单选题',
      confidence: 0.98,
      reviewed: true,
      regions: [{ id: 'r-1', page: 2, x: 8, y: 19, width: 84, height: 16 }],
    },
    {
      id: 'q-2',
      label: '函数单调性',
      note: '单选题',
      confidence: 0.96,
      reviewed: true,
      regions: [{ id: 'r-2', page: 2, x: 8, y: 38, width: 84, height: 24 }],
    },
    {
      id: 'q-3',
      label: '几何图形',
      note: '解答题',
      confidence: 0.71,
      reviewed: false,
      regions: [{ id: 'r-3', page: 2, x: 8, y: 66, width: 84, height: 21 }],
    },
    {
      id: 'q-4',
      label: '数列综合',
      note: '解答题',
      confidence: 0.94,
      reviewed: true,
      regions: [
        { id: 'r-4a', page: 3, x: 8, y: 19, width: 84, height: 70 },
        { id: 'r-4b', page: 4, x: 8, y: 20, width: 84, height: 25 },
      ],
    },
  ],
}

/** 校验 localStorage 里的草稿是否仍符合当前结构，用于丢弃过期数据。 */
export function isCropDraft(value: unknown): value is CropDraft {
  if (typeof value !== 'object' || value === null) return false
  const draft = value as Record<string, unknown>
  if (draft.mode !== 'vision' && draft.mode !== 'mineru') return false
  if (!Array.isArray(draft.questions) || draft.questions.length === 0) return false
  return draft.questions.every((item: unknown) => {
    if (typeof item !== 'object' || item === null) return false
    const question = item as Record<string, unknown>
    return typeof question.id === 'string'
      && typeof question.label === 'string'
      && typeof question.note === 'string'
      && typeof question.confidence === 'number'
      && typeof question.reviewed === 'boolean'
      && Array.isArray(question.regions)
      && question.regions.length > 0
      && question.regions.every((part: unknown) => {
        if (typeof part !== 'object' || part === null) return false
        const region = part as Record<string, unknown>
        return typeof region.id === 'string'
          && typeof region.page === 'number' && region.page >= 1 && region.page <= PAGE_COUNT
          && ['x', 'y', 'width', 'height'].every((key) => typeof region[key] === 'number' && Number.isFinite(region[key]))
      })
  })
}
