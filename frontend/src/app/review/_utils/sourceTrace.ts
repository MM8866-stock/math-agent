import { API_BASE_URL, type DraftSourceBlock } from '@/lib/api'

/**
 * 把来源页数组格式化为页码标签。
 *
 * 参数:
 * sourcePages: 草稿记录中的来源页数组。
 *
 * 返回:
 * 逗号分隔的页码文本；没有来源时返回未定位。
 */
export function sourcePagesLabel(sourcePages?: Array<Record<string, unknown>> | null) {
  const pages = (sourcePages || [])
    .map((item) => Number(item.page_no))
    .filter((pageNo) => Number.isFinite(pageNo))

  return pages.length > 0 ? pages.join('、') : '未定位'
}

/**
 * 把后端资源路径转换为浏览器可访问地址。
 *
 * 参数:
 * path: 后端返回的资源路径，可以是完整地址或接口相对路径。
 *
 * 返回:
 * 可用于图片组件的地址；无路径时返回 null。
 */
export function backendAssetUrl(path?: string | null) {
  if (!path) return null
  if (/^https?:\/\//.test(path)) return path
  if (!path.startsWith('/')) return path
  try {
    return `${new URL(API_BASE_URL).origin}${path}`
  } catch {
    return `${window.location.origin}${path}`
  }
}

/**
 * 获取 OCR 块在溯源面板中的展示文本。
 *
 * 参数:
 * block: 草稿来源 OCR 块。
 *
 * 返回:
 * 优先使用 Markdown 文本，其次普通文本，图片块返回占位文本。
 */
export function blockDisplayText(block: DraftSourceBlock) {
  return block.markdown_text || block.text || (block.block_type === 'image' ? '[图片]' : '')
}

/**
 * 把来源区域坐标格式化为短标签。
 *
 * 参数:
 * bbox: OCR 块或草稿来源区域。
 *
 * 返回:
 * 最多四个坐标键值组成的文本；无区域时返回 null。
 */
export function bboxLabel(bbox?: Record<string, unknown> | null) {
  if (!bbox) return null
  const entries = Object.entries(bbox)
    .filter(([, value]) => typeof value === 'number' || typeof value === 'string')
    .slice(0, 4)
  return entries.length > 0 ? entries.map(([key, value]) => `${key}:${value}`).join(' ') : null
}

