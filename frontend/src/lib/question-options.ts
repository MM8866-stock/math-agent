// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/question-options.ts）。
/**
 * 模块职责：题目选项的标签/文本身份模型，供题库详情、题干渲染和审核工作台共用。
 *
 * 选项身份由标签（A—H）表达：纯图选项 text 可为空但必须保留标签与配图关联，
 * 不按数组位置或图的数量重新生成标签。
 */

/** 选项标签的合法取值：A—H 单个大写字母，与后端结构化校验一致。 */
const OPTION_LABEL_RE = /^[A-H]$/

/** 判断一个值是不是合法选项标签。 */
export function isOptionLabel(value: unknown): value is string {
  return typeof value === 'string' && OPTION_LABEL_RE.test(value)
}

/** 已存储的一条选项：label 为 null 表示旧字符串数组形态（按位置显示）。 */
export interface StoredOption {
  label: string | null
  text: string
}

/** 读取选项数组及其对象容器，条目由各调用方按用途解析。 */
export function optionArray(value: unknown): unknown[] | null {
  if (Array.isArray(value)) return value
  if (!value || typeof value !== 'object' || !('options' in value)) return null
  const { options } = value
  return Array.isArray(options) ? options : null
}

/**
 * 从 options_json 里解析选项：字符串数组、{options: [{label, text}]} 容器与对象数组。
 *
 * 结构化纯图选项（text 为空）显式保留，不因空文本整组丢弃；
 * 任一条目 text 不是字符串时按不可核对处理，返回空数组，不猜标签。
 */
export function storedOptions(value: unknown): StoredOption[] {
  const options = optionArray(value)
  if (!options) return []

  const cleaned: StoredOption[] = []
  for (const item of options) {
    const record = item && typeof item === 'object' && !Array.isArray(item)
      ? item as Record<string, unknown>
      : null
    const text = typeof item === 'string' ? item : record?.text
    if (typeof text !== 'string') return []
    cleaned.push({
      label: typeof record?.label === 'string' && record.label.trim() ? record.label.trim() : null,
      text,
    })
  }
  return cleaned
}

/** 草稿里的一条选项：标签可空（旧字符串数组按位置显示），纯图选项文本为空但需配图关联。 */
export interface OptionDraft {
  label: string | null
  text: string
}

/** 配图与选项的关联视图：只需要 option_label 与 role。 */
export interface OptionFigureBinding {
  duplicate_of?: string | null
  excluded?: boolean | null
  option_label?: string | null
  role?: 'stem' | 'solution' | null
}

/**
 * 选项与配图关联的阻塞原因；返回 null 表示可以批准。
 *
 * 纯图选项（文本为空）必须有关联配图；配图关联的标签必须是实际存在的选项标签。
 * 不删除空选项，也不把待核对状态当成已通过。
 */
export function optionBindingProblem(options: OptionDraft[], figures: OptionFigureBinding[]): string | null {
  const labels = new Set(options.map((option) => option.label).filter((label): label is string => label !== null))
  const structured = labels.size > 0
  const seen = new Set<string>()
  for (const option of options) {
    if (option.label === null) {
      if (structured || !option.text.trim()) return '选项缺少标签：请先设置唯一的 A—H 标签，不会自动删除该选项。'
      continue
    }
    if (!isOptionLabel(option.label) || seen.has(option.label)) return '选项标签必须为唯一的 A—H：请核对重复或非法标签。'
    seen.add(option.label)
  }
  for (const option of options) {
    if (option.label === null) continue
    if (!option.text.trim() && !figures.some((figure) => !figure.duplicate_of && figure.excluded !== true && figure.role === 'stem' && figure.option_label === option.label)) {
      return `选项 ${option.label} 是纯图选项，还没有关联配图：请先绑定配图或补充文字，再保存或通过。`
    }
  }
  for (const figure of figures) {
    if (figure.excluded === true || figure.duplicate_of) continue
    if (figure.option_label && !labels.has(figure.option_label)) {
      return `配图关联的选项 ${figure.option_label} 不存在：请重新绑定或解除关联。`
    }
  }
  return null
}
