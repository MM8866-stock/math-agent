/**
 * 模块职责：列表用题干摘要的裁剪规则，去掉答案、解析与来源标记。
 */
const detailSection = /^\s*(?:#{1,6}\s*)?【(?:知识点|参考答案|答案|分析|详解|解析|解答)】/m

/** 列表只展示题干；导入文本中的答案、解析和来源标记留在详情页。 */
export function questionPreview(stem: string): string {
  const body = stem.replace(/\r\n?/g, '\n').split(detailSection, 1)[0]
  const preview = body
    .split('\n')
    .filter((line) => !/^\s*```/.test(line) && !/^\s*【题目标记】/.test(line))
    .join('\n')
    .replace(/<table\b[^>]*>[\s\S]*?<\/table>/gi, ' [表格] ')
    .replace(/<img\b[^>]*>/gi, ' [题图] ')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' [题图] ')
    .replace(/[ \t]*\n[ \t]*/g, '\n')
    .trim()

  return preview || '暂无题干'
}
