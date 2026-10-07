/** 裁剪画布的纯几何计算：坐标统一为页面归一化 0..1000，与清单 rect 一致。 */
export type PageRect = [number, number, number, number]
/** 页面归一化坐标点。 */
export type PagePoint = [number, number]
/** 框的八个拖拽手柄：四角与四边中点。 */
export type Handle = 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w'

/** 手柄的固定顺序，画布按此顺序渲染拖拽点。 */
export const HANDLES: readonly Handle[] = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w']
/** 拖拽和新画框允许的最小边长；更小的框视为误触。 */
export const MIN_EDGE = 4
const LIMIT = 1000

function clamp(value: number, low: number, high: number): number {
  return Math.min(high, Math.max(low, value))
}

/** 校验并规范化矩形；长度或数值不合法时返回 null。 */
export function asPageRect(rect: readonly number[]): PageRect | null {
  const [x0, y0, x1, y1] = rect
  if (rect.length !== 4 || x0 === undefined || y0 === undefined || x1 === undefined || y1 === undefined) return null
  if (![x0, y0, x1, y1].every(Number.isFinite) || x1 <= x0 || y1 <= y0) return null
  return [x0, y0, x1, y1]
}

/** 把屏幕坐标换算为页面坐标；页面尚未布局（宽高为 0）时返回 null。 */
export function pointInPage(clientX: number, clientY: number, box: { left: number; top: number; width: number; height: number }): PagePoint | null {
  if (!(box.width > 0) || !(box.height > 0) || !Number.isFinite(clientX) || !Number.isFinite(clientY)) return null
  return [clamp(((clientX - box.left) / box.width) * LIMIT, 0, LIMIT), clamp(((clientY - box.top) / box.height) * LIMIT, 0, LIMIT)]
}

/** 平移并保持尺寸，整框不越出页面。 */
export function moveRect(rect: PageRect, dx: number, dy: number): PageRect {
  const [x0, y0, x1, y1] = rect
  const width = x1 - x0
  const height = y1 - y0
  const left = clamp(x0 + dx, 0, Math.max(0, LIMIT - width))
  const top = clamp(y0 + dy, 0, Math.max(0, LIMIT - height))
  return [left, top, left + width, top + height]
}

/** 拖动边或角：只改对应边，截断在页面内，且不小于最小边长。 */
export function resizeRect(rect: PageRect, handle: Handle, dx: number, dy: number): PageRect {
  let [x0, y0, x1, y1] = rect
  if (handle.includes('w')) x0 = clamp(x0 + dx, 0, Math.max(0, x1 - MIN_EDGE))
  if (handle.includes('e')) x1 = clamp(x1 + dx, Math.min(LIMIT, x0 + MIN_EDGE), LIMIT)
  if (handle.includes('n')) y0 = clamp(y0 + dy, 0, Math.max(0, y1 - MIN_EDGE))
  if (handle.includes('s')) y1 = clamp(y1 + dy, Math.min(LIMIT, y0 + MIN_EDGE), LIMIT)
  return [x0, y0, x1, y1]
}

/** 两点画框；过小视为点击，返回 null。 */
export function drawRect(start: PagePoint, end: PagePoint): PageRect | null {
  const x0 = clamp(Math.min(start[0], end[0]), 0, LIMIT)
  const y0 = clamp(Math.min(start[1], end[1]), 0, LIMIT)
  const x1 = clamp(Math.max(start[0], end[0]), 0, LIMIT)
  const y1 = clamp(Math.max(start[1], end[1]), 0, LIMIT)
  if (x1 - x0 < MIN_EDGE || y1 - y0 < MIN_EDGE) return null
  return [x0, y0, x1, y1]
}

/** 方向键微调：普通 1、Shift 10 个单位；非方向键返回 null。 */
export function nudgeRect(rect: PageRect, key: string, large: boolean): PageRect | null {
  const step = large ? 10 : 1
  const delta: Record<string, PagePoint> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }
  const move = delta[key]
  return move ? moveRect(rect, move[0], move[1]) : null
}

/** 求多个矩形的最小外接矩形；空数组返回 null。 */
export function unionRect(rects: readonly PageRect[]): PageRect | null {
  if (!rects.length) return null
  return [
    Math.min(...rects.map((rect) => rect[0])), Math.min(...rects.map((rect) => rect[1])),
    Math.max(...rects.map((rect) => rect[2])), Math.max(...rects.map((rect) => rect[3])),
  ]
}
